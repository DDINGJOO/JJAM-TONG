"""Attach bounded operator-declared display metadata to the raw API inventory."""
import json
from pathlib import Path

from .api_presentation import parse_config, present_endpoints

MAX_PRESENTATION_BYTES = 1024 * 1024
MAX_PRESENTATION_ENTRIES = 4096


class APIPresentationWorkspace:
    def __init__(self, workspace, config=None):
        self.workspace = workspace
        self.config = None
        if config is not None:
            path = Path(config)
            if path.is_symlink() or not path.is_file():
                raise ValueError("API presentation requires a regular configuration file")
            with path.open("rb") as stream:
                raw = stream.read(MAX_PRESENTATION_BYTES + 1)
            if len(raw) > MAX_PRESENTATION_BYTES:
                raise ValueError("API presentation configuration exceeds byte budget")
            self.config = json.loads(raw)
            parse_config(self.config)
            if len(self.config["endpoints"]) > MAX_PRESENTATION_ENTRIES:
                raise ValueError("API presentation configuration exceeds entry budget")

    def __getattr__(self, name):
        return getattr(self.workspace, name)

    def endpoints(self, params):
        result = self.workspace.endpoints(params)
        # The declaration changes presentation only; retain the source query's
        # paging, filters, generation checks, order and complete raw records.
        return {**result, **present_endpoints(result["items"], self.config),
                "presentationCountsScope": "RETURNED_PAGE"}
