# protected-codex-proxy

**[One-agent repository trial](BROKER.md)** adds private paginated reads,
output checks,
private edit proposals and a separate owner-reviewed Git publishing command.
Read the disclosure limits before enabling it.

**[Try the virtual workspace](VIRTUAL.md)** for native text chat, a names-only
file picker and separate chat history on Linux. This mode rejects direct
shell, Git and host file requests. Use it only with a trusted test owner.

See the [bulk disclosure threat model](THREAT-MODEL.md) for the controls required before private development.

## Original marker relay

An experimental SSH adapter and bidirectional JSON-RPC relay for Codex Desktop.
It replaces the synthetic literal `DEMO_PRIVATE` with `[FILTERED]` as messages
pass between a client and an official Codex App Server.

> **Use an isolated, disposable machine with synthetic data only.** Anyone who
> can reach the relay can request file access and command execution with the
> backend account's privileges. This demo cannot protect a private repository.

```text
Codex Desktop → SSH forced command → codex app-server proxy
                                          ↕ front.sock
                                     Python relay
                                          ↕ back.sock
                                    Codex App Server
```

## Try it locally

Use Linux or macOS, Python 3.9+ and the [Codex CLI](https://developers.openai.com/codex/cli/).
The protocol experiment used CLI 0.177.4. Desktop startup commands vary by version.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest -v
.venv/bin/python smoke.py
```

The tests cover text and Base64 deltas at every split point, interleaved
streams, nested values and SSH dispatch. The smoke test starts the installed
CLI and relay with a temporary home, sends an actual WebSocket initialize
request and shuts down both children. Expect `App Server initialize OK`.
No login or model turn is needed.

## Which account is used?

The backend defaults to the account shown by `codex login status` in the
shell that launches it. It inherits an existing `CODEX_HOME` or lets Codex
use its normal default. No credential copying or forwarding is required.
On a Mac running the backend locally, this is the Mac CLI account. With
[Desktop over SSH](https://learn.chatgpt.com/docs/remote-connections),
the backend runs on the SSH host. Signing in on your laptop alone does
not authenticate that host.

**Only connect your own trusted client.** The normal Codex home may also
expose history, configuration, tools and account usage. Never share an
owner's backend with employees. Use a dedicated OS account per user.
For a separate Codex home run `python3 backend.py --isolated` instead.
This changes the home directory only and provides no OS isolation.

## Optional Desktop experiment

Use a fresh unprivileged Linux VM with no sensitive mounts, unrelated credentials,
other workloads or network access to private services. Use a dedicated SSH
key and account. Place the CLI in ~/.local/bin, /usr/local/bin or /usr/bin.
Run these commands from the checkout in two terminals on that VM.

**Terminal 1** starts the backend in an empty workspace.

```sh
codex login status
python3 backend.py
```

**Terminal 2** starts the relay.

```sh
.venv/bin/python proxy.py
```

On the VM, restrict the dedicated test public key in the test account's
`~/.ssh/authorized_keys` with the following prefix. Replace the absolute path
and append the public key on the same line. Keep your administrative access separate.

```text
restrict,command="/usr/bin/python3 /opt/protected-codex-proxy/adapter.py" ssh-ed25519 REPLACE_WITH_TEST_PUBLIC_KEY
```

On the client, add an alias to ~/.ssh/config using your VM's host and account.

```sshconfig
Host codex-proxy-demo
    HostName demo.example.invalid
    User demo
    IdentityFile ~/.ssh/codex-demo
    IdentitiesOnly yes
    ForwardAgent no
```

Verify the VM's host key through a trusted channel. Test the version route with
`ssh codex-proxy-demo 'command -v codex && codex --version'`. Add the alias in
Desktop under Settings → Connections → SSH. The adapter recognizes the
version probe, bootstrap check and proxy request. It dispatches fixed actions
without evaluating the supplied shell script. The relay and backend must
already be running. Keep port forwarding disabled even if Desktop reports
an optional MCP forwarding failure.

The original prototype reached Desktop initialization, auth status and
thread listing before reporting login required. This portable version has
a local CLI smoke test. Signed-in Desktop rendering, subscription attribution
and compatibility with other Desktop builds remain unverified.

## Limits and trust model

- Both directions use the same transformation. It affects JSON string values,
  including potentially identifiers. It cannot change text already shown locally.
- Four delta methods get per-stream buffering. An incomplete marker prefix at
  stream end can be dropped. Other methods only match within each string.
  Encodings, other output channels, history and arbitrary code are outside scope.
- The relay has no authorization policy or sandbox. SSH restrictions alone do
  not contain App Server RPCs. The server, model provider and local session
  storage may receive or retain unfiltered content.
- Keep sockets private. Stop both foreground processes and dispose of the VM
  when finished. Never contribute credentials, production transcripts or private code.

See the [App Server protocol](https://developers.openai.com/codex/app-server/).
Independent project. MIT licensed. Codex is a separate dependency.
