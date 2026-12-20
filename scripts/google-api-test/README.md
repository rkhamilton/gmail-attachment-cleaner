# Google API test scripts

Scripts for the [Google API test plan](../../docs/plans/google-api-test/plan.md). They work only on the one spare Gmail account you sign in to, and stop if the account is different. They need [uv](https://docs.astral.sh/uv/).

The Google client file, sign-in, backups of changed messages, and a ledger of what was added, changed and deleted are kept in `scratch/google-api-test/` at the top of the repo, which git ignores.

## Run the tests

Run these in this folder. First save the client JSON file from Google as `scratch/google-api-test/client.json`.

| Test | Command | Changes the mailbox |
|---|---|---|
| A. Sign in | `uv run signin.py spare.account@gmail.com` | No |
| A. After 8 days | `uv run signin.py --check` | No |
| Setup | `uv run add_messages.py old` | Adds 6 messages |
| B. Remove attachments | `uv run clean.py remove --search "subject:lake"` | Only with `--run` |
| C. Downsize pictures | `uv run clean.py downsize --search "subject:garden"` | Only with `--run` |
| D. List cleaned messages | `uv run originals.py list` | No |
| D. Undo | `uv run originals.py undo ID` | Restores the original, deletes the copy |
| D. Permanent delete | `uv run originals.py delete ID` | Permanently deletes the original |
| E. Fill the mailbox | `uv run add_messages.py bulk 2000` | Adds 2,000 small messages |
| E. Index speed | `uv run index_speed.py` | No |
| E. Thumbnails | `uv run thumbnails.py` | No |
| F. Image formats | `uv run formats.py EMAIL` | Adds 4 messages |

## Check the scripts

`uv run pytest` tests the message rebuilding and the IMAP parsing without using Gmail.
