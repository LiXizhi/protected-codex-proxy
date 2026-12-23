# One-agent repository trial

This optional mode adds four server-owned tools to **new** native Desktop chats.
It lets one Codex agent investigate a limited source excerpt and propose an
edit. It cannot run a build, invoke arbitrary network requests or publish
without an owner. Keep the test alias private.

## Try it

Open a new chat in `/workspace` and ask:

> Use repo_status. Which revision is pinned, does the remote match, and how many bytes remain?

> Use repo_find to locate a source file by name. Do not read the source yet.

> Inspect a single excerpt from the file and explain its purpose. Propose a
> small comment improvement for review. Return only the review ID and summary.

Existing chats created without tools retain their old capabilities. The
[experimental dynamic tools protocol](https://developers.openai.com/codex/app-server/)
persists tool definitions with each new thread. No second model sees the prompt.

| Tool | Permitted effect |
|---|---|
| repo_status | Check one configured Git branch over SSH and return base revision, match, source budget and file count |
| repo_find | Match a path substring, at most 12 names per call |
| repo_excerpt | Return at most 1,536 bytes from an eligible blob at a one-based line |
| repo_propose | Store one private replacement inside a previously granted excerpt in this thread |

The budget is **8,192 bytes and 80 recorded operations for the lifetime
of one broker state**. Repeated reads count again. Every chat and connection
shares the same SQLite ledger. Reconnects and restarts do not replenish it.
The model can quote, encode or reveal any granted bytes, including a complete
small file. Do not enable access to files that cannot tolerate that disclosure.
The limit covers bytes supplied through the broker, not other accounts,
credentials, old chat data or other access paths.

## Provision once on a trusted test host

Follow [virtual mode](VIRTUAL.md) first. Keep the broker state **outside**
the project, chat state and shared or backed-up folders. Use a private
operator account. The example assumes an existing trusted checkout and a
GitHub SSH URL. Review the remote, branch, directory scope, tracked paths,
submodules and repository access policy before enabling reads.

```sh
umask 077
state="$HOME/.private-review"
checkout="$HOME/src/example"
python3 broker.py "$state" init "$checkout" git@github.com:ORG/REPO.git main src
.venv/bin/python virtual.py "$HOME/.codex-virtual" --broker "$state"
```

Use the same forced command as virtual mode. Never expose the operator shell.
Optional operator-controlled SSH settings live in `$state/ssh_config`.
Preverify host keys. Use a dedicated least-privilege identity and a trusted
config. Do not grant access to the owner's other repositories.

The private bare Git directory borrows the original checkout's object store.
The base is the selected branch's local HEAD at provisioning. Keep that revision
reachable. Uncommitted changes are not included. Eligible files must be regular
non-executable tracked C/C++ headers or sources or Lua files under the selected
prefix, at most 1 MiB, without hidden components. The file picker manifest is
separate. A proposal stores a full candidate blob privately. Protect both the
database and Git objects as source. Never reset or recreate state to bypass
exhausted limits.

## Owner review and publication

Run only in a separate trusted owner session. Examine the **entire diff** for
unintended behavior, data export, build hooks and secrets. Treat the diff as
untrusted data. Confirm that your remote and CI are appropriate for a new
branch. Each proposal is independent and based on the pinned revision.

```sh
python3 broker.py "$state" review REVIEW_ID
python3 broker.py "$state" dry-run REVIEW_ID --approve-tree REVIEWED_TREE_HASH
```

Only after a human approves that exact tree, use
`python3 broker.py "$state" publish REVIEW_ID --approve-tree REVIEWED_TREE_HASH`.
Publication checks the remote base, reconstructs the candidate tree and
requires the reviewed hash. It targets only the pinned origin's
`protected-review/REVIEW_ID` branch. It never force-pushes or merges.
The client cannot select a remote or invoke this CLI. No personal checkout
files, index or branch refs are changed.

## Limits

The prompt screen uses simple English and Chinese patterns. It can miss
indirect requests and reject benign ones. The important controls are the
small input budget, absence of a direct checkout or shell, server-created
tool calls, fixed destination and separate publisher. Raw tool records are
filtered from the client but private model input and session storage can
contain granted source. The host account and provider must be approved for
this use. Network access remains enabled for inference and the Git check.
This deployment has no host-wide outbound firewall, tenant isolation, build
runner, shared-disk integration or general web tool. The owner OS account,
relay, operator and inference provider remain trusted. This is not a guarantee
against bulk leakage following compromise of those components. See the
[threat model](THREAT-MODEL.md).
