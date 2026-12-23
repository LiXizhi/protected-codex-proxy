# One-agent repository trial

This optional mode adds five server-owned tools to **new** native Desktop chats.
It lets one Codex agent read the approved snapshot in pages and propose an
edit. It cannot run a build, invoke arbitrary network requests or publish
without an owner. Keep the test alias private.

## Try it

Open a new chat in `/workspace` and ask:

> Use repo_status. Which revision is pinned, does the remote match, and how many code output bytes remain?

> Use repo_find to locate a source file by name. Do not read the source yet.

> Read the file, continuing with repo_page as needed. Explain its purpose. Propose a
> small comment improvement for review. Return only the review ID and summary.

Existing chats created without tools retain their old capabilities. The
[experimental dynamic tools protocol](https://developers.openai.com/codex/app-server/)
persists tool definitions with each new thread. No second model sees the prompt.

| Tool | Permitted effect |
|---|---|
| repo_status | Check one configured Git branch over SSH and return base revision, match, remaining code output allowance and file count |
| repo_find | Match a path substring, at most 12 names per call |
| repo_excerpt | Start a private read at a one-based line, up to 32 KiB per page |
| repo_page | Continue from the previous next_offset until it is null |
| repo_propose | Store one private replacement inside a previously granted excerpt in this thread |

## Output policy

There is no broker quota on total code read or number of operations. The
32 KiB page size keeps individual tool messages manageable. The selected
model, requested reasoning effort and normal context and subscription limits
still apply. Use a new thread after upgrading to get the continuation tool.

The gate drops raw text deltas and checks each completed assistant message
before releasing it to Desktop. A released message appears in one update.
It removes tool records, plans, reasoning, generated titles and private errors.
User messages and approved responses are matched by digest for history.
Previously unseen history is withheld. Earlier client caches are unaffected.

The default allowance for **messages classified as code** is 512 UTF-8 bytes
per turn and 8,192 bytes across the broker state, shared by all connections
and persisted across restarts. A mixed message is charged in full. If it
exceeds either limit, the entire message is replaced with a notice. Ordinary
prose is free. Approved history replay does not spend the allowance again.
The ledger begins at upgrade and does not count old input bytes.

The gate checks syntax, normalized source fragments, adjacent replies and
common encoding, link and secret patterns. The in-memory matcher loads all
approved Git blobs at startup. Size the host for that corpus and keep the
prefix narrow. The private ledger stores prompt and output fingerprints,
short user-provided thread labels and a short normalized boundary suffix.
Protect it like source code. Do not share the state's chat profile with another
service, a raw App Server endpoint or a less restrictive proxy.

**This is a heuristic filter.** It can withhold legitimate explanations and
miss transformations, paraphrases, short fragments or covert channels.
It cannot put a strict upper bound on total information disclosed through
free text. If source must never be revealed, use the names-only endpoint
without a broker or a separate human release process.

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
prefix without hidden components. The file picker manifest is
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
output gate, absence of a direct checkout or shell, server-created
tool calls, fixed destination and separate publisher. Raw tool records are
filtered from the client but private model input and session storage can
contain entire files. A hosted model receives the requested pages. The host account and provider must be approved for
this use. Network access remains enabled for inference and the Git check.
This deployment has no host-wide outbound firewall, tenant isolation, build
runner, shared-disk integration or general web tool. The owner OS account,
relay, operator and inference provider remain trusted. This is not a guarantee
against bulk leakage following compromise of those components. See the
[threat model](THREAT-MODEL.md).
