#[path = "../../jjamtong/sdk/rust/http_trace.rs"]
mod http_trace;

use http_trace::Capture;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, TcpListener, TcpStream};
use std::time::Duration;

const HEADER_LIMIT: u64 = 8192;

fn invalid() -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, "invalid demo HTTP request")
}

fn respond(
    capture: &Capture,
    mut socket: TcpStream,
    status: u16,
    reason: &str,
    channel: &mut impl Write,
) -> io::Result<()> {
    socket.set_read_timeout(Some(Duration::from_secs(3)))?;
    socket.set_write_timeout(Some(Duration::from_secs(3)))?;
    let mut request = String::new();
    let mut reader = BufReader::new((&socket).take(HEADER_LIMIT + 1));
    while !request.ends_with("\r\n\r\n") {
        if reader.read_line(&mut request)? == 0 || request.len() as u64 > HEADER_LIMIT {
            return Err(invalid());
        }
    }
    let mut lines = request.trim_end_matches("\r\n\r\n").split("\r\n");
    let route = lines
        .next()
        .and_then(|line| line.strip_prefix("GET "))
        .and_then(|line| line.strip_suffix(" HTTP/1.1"))
        .ok_or_else(invalid)?;
    let headers = lines
        .map(|line| line.split_once(':').map(|(key, val)| (key, val.trim_matches([' ', '\t']))))
        .collect::<Option<Vec<_>>>()
        .ok_or_else(invalid)?;
    let span = capture.begin(route, &headers)?;
    let echo = span.context.header();
    let response = span.complete(status)?;
    let length = if status == 204 { "" } else { "Content-Length: 0\r\n" };
    write!(
        socket,
        "HTTP/1.1 {status} {reason}\r\nConnection: close\r\n{length}traceparent: {echo}\r\n\r\n"
    )?;
    response.emit(channel)
}

fn main() -> io::Result<()> {
    let capture = Capture::from_env()?;
    let mut channel = io::stdout().lock();
    let listener = match TcpListener::bind((Ipv4Addr::LOCALHOST, 0)) {
        Ok(listener) => listener,
        Err(_) => {
            writeln!(&mut channel, "LISTENER_UNAVAILABLE")?;
            return channel.flush();
        }
    };
    capture.ready(listener.local_addr()?.port(), &mut channel)?;
    for (status, reason) in [(204, "No Content"), (503, "Service Unavailable")] {
        respond(&capture, listener.accept()?.0, status, reason, &mut channel)?;
    }
    Ok(())
}
