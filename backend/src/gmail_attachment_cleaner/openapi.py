"""Print the API description, from which the interface's TypeScript types are generated.

Run by `npm run api-types` in frontend/.
"""

import json
from pathlib import Path

from .core import Core
from .server import Broadcaster, ServerConfig, create_app
from .storage import Storage


def schema() -> dict:
    core = Core(Storage(Path()), google=None, saved=None, open_mailbox=None)
    return create_app(core, ServerConfig(port=0, token=""), Broadcaster()).openapi()


if __name__ == "__main__":
    print(json.dumps(schema(), indent=2))
