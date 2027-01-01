//! Trace context and stdout evidence for a cooperating local HTTP server.
use std::env;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::time::Instant;

pub const SESSION_HEADER: &str = "X-JJAM-Session";

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid local HTTP trace evidence")
}

fn valid_id(value: &str, length: usize) -> bool {
    value.len() == length
        && value.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        && value.bytes().any(|b| b != b'0')
}

pub struct Context<'a> {
    pub trace_id: &'a str,
    pub parent_id: &'a str,
}

impl<'a> Context<'a> {
    pub fn parse(header: &'a str) -> io::Result<Self> {
        let mut parts = header.split('-');
        match (parts.next(), parts.next(), parts.next(), parts.next(), parts.next()) {
            (Some("00"), Some(trace_id), Some(parent_id), Some("01"), None)
                if valid_id(trace_id, 32) && valid_id(parent_id, 16) =>
            {
                Ok(Self { trace_id, parent_id })
            }
            _ => Err(invalid()),
        }
    }

    pub fn header(&self) -> String {
        format!("00-{}-{}-01", self.trace_id, self.parent_id)
    }
}

pub struct Capture {
    session: String,
    build: String,
    route: String,
}

impl Capture {
    pub fn from_env() -> io::Result<Self> {
        let session = env::var("JJAM_SESSION").map_err(|_| invalid())?;
        let route = env::var("JJAM_RUST_ROUTE").map_err(|_| invalid())?;
        if !valid_id(&session, 32)
            || !route.starts_with('/')
            || route.len() > 128
            || route.contains("//")
            || !route.bytes().all(|b| b.is_ascii_alphanumeric() || b"/_-".contains(&b))
        {
            return Err(invalid());
        }
        let executable = fs::metadata(env::current_exe()?)?;
        let build = format!("{}:{}", executable.dev(), executable.ino());
        Ok(Self { session, build, route })
    }

    pub fn ready(&self, port: u16, channel: &mut impl Write) -> io::Result<()> {
        writeln!(channel, "READY\t{}\t{}\t{port}", self.session, self.build)?;
        channel.flush()
    }

    pub fn begin<'a>(
        &'a self,
        route: &str,
        headers: &[(&str, &'a str)],
    ) -> io::Result<Observation<'a>> {
        let started = Instant::now();
        let session = one_header(headers, SESSION_HEADER)?;
        if route != self.route || session != self.session {
            return Err(invalid());
        }
        let context = Context::parse(one_header(headers, "traceparent")?)?;
        let mut entropy = File::open("/dev/urandom")?;
        let mut bytes = [0; 8];
        while bytes == [0; 8] {
            entropy.read_exact(&mut bytes)?;
        }
        let id = u64::from_be_bytes(bytes);
        Ok(Observation { capture: self, context, id, started })
    }
}

fn one_header<'a>(headers: &[(&str, &'a str)], name: &str) -> io::Result<&'a str> {
    let mut values = headers.iter().filter(|(key, _)| key.eq_ignore_ascii_case(name));
    let (_, value) = values.next().ok_or_else(invalid)?;
    if values.next().is_some() {
        return Err(invalid());
    }
    Ok(value)
}

pub struct Observation<'a> {
    capture: &'a Capture,
    pub context: Context<'a>,
    id: u64,
    started: Instant,
}

impl<'a> Observation<'a> {
    /// Take the final timestamp before sending the response.
    pub fn complete(self, status: u16) -> io::Result<Completed<'a>> {
        if !(200..=599).contains(&status) {
            return Err(invalid());
        }
        let nanos = self.started.elapsed().as_nanos();
        Ok(Completed { observation: self, status, nanos })
    }
}

pub struct Completed<'a> {
    observation: Observation<'a>,
    status: u16,
    nanos: u128,
}

impl Completed<'_> {
    /// Emit only after the response was written successfully.
    pub fn emit(self, channel: &mut impl Write) -> io::Result<()> {
        let span = self.observation;
        let app = span.capture;
        writeln!(
            channel, "SPAN\trust-server\t{}\t{}\t{}\t{}\t{:016x}\t{}\t{}\t{}\t0",
            app.session, app.build, app.route, span.context.trace_id, span.id,
            span.context.parent_id, self.status, self.nanos
        )?;
        channel.flush()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sampled_traceparent_profile() {
        let value = "00-0123456789abcdef0123456789abcdef-89abcdef01234567-01";
        assert_eq!(Context::parse(value).unwrap().header(), value);
        for invalid in [
            value.to_uppercase(),
            value.replace("00-", "01-"),
            value.replace("-01", "-00"),
            value.replace("0123456789abcdef0123456789abcdef", &"0".repeat(32)),
            value.replace("89abcdef01234567-01", "0000000000000000-01"),
            format!("{value}-extra"),
            format!(" {value}"),
        ] {
            assert!(Context::parse(&invalid).is_err(), "{invalid}");
        }
        assert!(one_header(&[("Traceparent", value), ("traceparent", value)], "traceparent").is_err());
        assert!(one_header(&[], "traceparent").is_err());
    }
}
