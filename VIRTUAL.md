# Virtual workspace for Codex Desktop

Use a dedicated test SSH alias. In Desktop choose **Add project** on that
host, enter `/workspace`, then open a **new chat**. Ask “Draft a regression test plan for a fullscreen mouse offset.”
The folder picker lists names only. File preview, file fetching, Git changes,
terminal sessions, local image input and MCP calls are unavailable. Chat has
no source body or filename manifest in its instructions. Previously cached
files and project names may remain on a client. Nested folders use one shared
virtual chat workspace. See the [threat model](THREAT-MODEL.md).

See [repository access with output checks](BROKER.md) for a separate opt-in mode.

## Optional names-only snapshot

On a trusted machine, run `python3 names.py /path/to/approved/repo > names.json`.
Review the names and place the manifest in the private service state directory
before starting. This exports regular tracked file paths at HEAD without
opening file bodies. Dot paths, links and submodules are excluded. Names can
still be sensitive. Do not publish the manifest or let a worker modify it.
Without a manifest the service shows synthetic names only.

## Run on a test host

Requires Linux x86-64 with [Landlock](https://docs.kernel.org/userspace-api/landlock.html)
ABI 5+, a standalone static Codex CLI in PATH (tested with 0.177.4),
Python 3.10+, and an existing file-based ChatGPT login for the test owner.
Use a fresh private state directory outside any repository. Start in the checkout.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest -v
codex login status
.venv/bin/python virtual.py "$HOME/.codex-virtual"
```

In a second shell, use the same directory for the check and SSH adapter.
The first command checks the names-only project, rejects restricted requests
and checks history. The second also runs one billable model turn.

```sh
.venv/bin/python check_virtual.py "$HOME/.codex-virtual/front.sock"
.venv/bin/python check_virtual.py "$HOME/.codex-virtual/front.sock" --chat
```

Use the SSH configuration instructions in the [README](README.md), replacing
the forced command with the following example. Substitute absolute paths on
the host. The state directory must match the running service.

```text
restrict,command="/usr/bin/python3 /opt/protected-codex-proxy/adapter.py --virtual /home/demo/.codex-virtual" ssh-ed25519 REPLACE_WITH_TEST_PUBLIC_KEY
```

Run only the virtual service on this alias. Disable the previous relay and
close previous sessions when migrating. Do not give anyone an unrestricted
SSH route to the same account. A forced command does not protect other keys.

## Data flow and limits

- SSH invokes fixed version, bootstrap and proxy actions. Desktop speaks its
  normal WebSocket protocol to a private Unix socket. The proxy serves file
  requests from memory. No client-supplied path is opened on the host.
- Each connection gets a Codex App Server over stdio. The proxy rebuilds
  supported requests, pins the working directory and read-only policy, supplies
  demo content and rejects unknown methods. The history view is limited to
  the latest 100 entries in the dedicated profile. Text turns can stream,
  resume and be interrupted. No file contents are supplied as workspace context. No private developer agent is invoked.
- The Linux launcher restricts file opens and execution before starting the
  server. It enables read-only access to the CLI, selected runtime files and
  the owner's login file through a symlink. It provides private writable
  profile and temporary directories. It never copies the owner's session
  database. Reconnect after credential rotation. The process cannot renew
  the original file in place.
- **Single-owner experiment only.** The virtual profile is shared across
  connections to this instance. It can expose account metadata and consumes
  the host login's quota. The trusted gateway still runs as the OS user.
  Landlock here does not isolate networking, socket connections, metadata
  lookups or all process interactions. Keep the host and login dedicated to
  the tester. Do not use this instance as a multi-user security boundary.
- The virtual host cannot build, test or change a private repository. Adding
  those operations requires a separate trusted worker and approved outputs.
  No transcript filter can remove content already saved by a client.
