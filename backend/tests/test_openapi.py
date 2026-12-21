import json
from pathlib import Path

from gmail_attachment_cleaner.openapi import schema

COMMITTED = Path(__file__).resolve().parents[2] / "frontend" / "src" / "api" / "openapi.json"


def test_interface_types_match_the_server():
    # If this fails, run `npm run api-types` in frontend/ to regenerate the interface's types.
    assert json.loads(COMMITTED.read_text()) == schema()
