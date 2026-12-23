# Contributing

**Bug reports and ideas are welcome.** [Open an issue](https://github.com/rkhamilton/gmail-attachment-cleaner/issues/new/choose). Issues are public, so leave out email addresses and anything from your mailbox. Report security problems [privately](SECURITY.md).

**Pull requests aren't accepted.** This app changes people's email, and I can't review outside code as carefully as that needs. If you have a fix in mind, describe it in an issue.

**Forks are welcome.** The [MIT license](LICENSE) lets you change the app and share your version.

## Working on your own copy

Read [AGENTS.md](AGENTS.md) first. Its rules protect Gmail accounts from being limited or losing email, and apply whether or not you use an AI assistant. [Architecture](docs/architecture.md) explains how the app is built, and why.

Install the [requirements](README.md#requirements), then set up the interface:

```sh
cd frontend
fnm install
fnm exec --using=.node-version -- npm ci
```

On Windows, write `npm.cmd` instead of `npm` in this command and the ones below, because fnm can't find `npm` there.

uv installs the backend's packages the first time you run a command in `backend/`.

### Try it with a demo mailbox

This runs the app with 3,000 made-up emails. It needs no Google account and never contacts Google.

```sh
cd frontend
fnm exec --using=.node-version -- npm run build
cd ../backend
uv run python -m tests.e2e_server --port 8798 --signed-in
```

Then open `http://127.0.0.1:8798/api/session?token=e2e-token`.

### Run the tests

```sh
cd backend
uv run pytest
uv run ruff check .
```

```sh
cd frontend
fnm exec --using=.node-version -- npm test
fnm exec --using=.node-version -- npm run lint
```

The whole-app tests run the built interface in a browser, which Playwright downloads the first time:

```sh
cd frontend
fnm exec --using=.node-version -- npm exec playwright install chromium
fnm exec --using=.node-version -- npm run build
fnm exec --using=.node-version -- npm run test:e2e
```

These never contact Google. Tests marked `live` do, and are left out unless you ask for them. Use them only with a spare Gmail account.
