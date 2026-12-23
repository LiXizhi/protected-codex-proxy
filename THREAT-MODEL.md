# Preventing bulk source disclosure

## Decision

Give the employee-facing service **no source checkout, no credentials for one,
and no route to a general-purpose service that has one**. A second model can
separate conversations, but it cannot enforce these properties. A private
agent with unrestricted network access could comply with an upload request.
A private agent with no network could still copy source into an approved
download, a test report, a patch or a sequence of chat responses.

Assume that an employee controls their SSH client and every request, including
requests the official desktop UI never sends. Treat model output, user input,
repository instructions, dependencies and build steps as untrusted. Also
consider accidental release, compromised service accounts and curious insiders.
This inventory covers channel families, not every possible encoding or future
protocol extension.

## Optional access with an output gate

The [one-agent trial](BROKER.md) allows unlimited private reads within a
pinned source scope. Any approved file can reach the inference provider
and private session logs. The output gate meters detected code, withholds
some suspicious replies and hides raw tool traffic. It does not guarantee
confidentiality of arbitrary free text. This is a single-owner experiment.
The following baseline refers to virtual mode without that opt-in.

## Current experiment

The virtual endpoint serves a static manifest of names. It denies file bodies,
direct processes and Git operations, uses a dedicated chat profile, and starts
the model backend with Linux filesystem restrictions. No worker edits a private
repository. The original marker relay is unsafe for this use. The virtual
instance still trusts its operator, host, account, gateway and model provider.
Its model connection has network access. It does not enforce private-worker
network isolation, independent identities per client or artifact review.
Never share an owner's test endpoint with employees.

## Channel inventory and controls for a private worker

| Where bulk data can escape | Required control |
|---|---|
| Picker, preview, file links, editor, attachments, watch events | Serve a reviewed names-only snapshot. Deny file bodies, links, raw filesystem RPCs and arbitrary file handles. |
| Names, directory structure, sizes, timestamps, newly created paths | Publish only reviewed immutable names. Exclude sensitive names, sizes and timestamps. Workers cannot write the manifest. Names themselves are downloadable. |
| Changes, history, blame, search, generated patches, snippets | Keep Git objects, branches, diffs, indexes and snippets private. Show fixed statuses or owner-reviewed excerpts only. |
| Desktop shell, task runner, debugger, language servers and future RPC methods | Rebuild allowed requests. Reject arbitrary processes, tools and configuration overrides. Test against a raw client. |
| Chat replies, repeated requests, translations, encoded content and follow-up turns | Never forward free text from the privileged side automatically. Generate public explanations from public inputs. Limit cumulative reviewed excerpts across accounts and time. |
| Model tools, plugins, web search, MCP, browser and other agents | Remove unneeded capabilities. Give each tool a scoped service identity. Validate arguments and outputs outside the model. |
| Git push, mirrors, forks, pull requests and external repository APIs | Keep repository write credentials out of the worker. A separate publisher pins one internal repository and destination branch, accepts reviewed changes and rejects user-selected destinations. |
| Web uploads, file sharing, email, webhooks, messaging, package and container registries | No general outbound connectivity from code execution. Block arbitrary HTTP and TLS destinations, including user-controlled paths on otherwise trusted platforms. |
| DNS, IPv6, non-HTTP protocols, tunnels and reverse connections | Use an isolated network namespace or VM with no external route, DNS, inherited connections or forwarding. Enforce at host or network level and verify both IP families. |
| Local services, Unix sockets, SSH agents, container daemons, cloud metadata and internal relays | Remove host sockets, shared IPC, forwarded credentials, host networking and metadata access. Separate service users and least-privilege network zones. |
| Local copies, archives, temp files, symlinks, shared volumes, synced folders and other users' workspaces | Use disposable private storage and a minimal source snapshot. No shared writable mount or employee login to the worker. Export only through a separate reviewer. |
| Build scripts, tests, hooks, dependencies, package installers and CI jobs | Treat all execution as arbitrary code. Use offline pinned dependencies, isolated runners, no publication secrets, and separate trusted workflow definitions. |
| Generated binaries, installers, test versions, assets, source maps, debug symbols and unexpected embedded data | Never release arbitrary worker output. Review source changes first, rebuild from the approved commit in a trusted release pipeline, inspect outputs and sign only reviewed artifacts. |
| Modified application behaviour after installation | Review network, file and telemetry changes. Test the released application in isolation with monitoring. A successful build does not establish safety. |
| Compiler errors, test output, progress messages, crash dumps and stack traces | Convert private output to fixed result codes at a trusted boundary. Keep raw output and crash data restricted. |
| Screenshots, rendered previews, remote desktop, clipboard, audio, recordings and print | Do not expose the worker desktop or arbitrary rendered output. Review media before publication. Anything visible can be recorded. |
| Threads, shared links, exports, transcripts, embeddings, indexing and model memory | Separate users and profiles. Keep private model sessions, retrieval stores, artifacts and history inaccessible to the public service. Revoke old routes and handle pre-existing client caches. |
| Remote model requests and provider retention | Source sent to a hosted model leaves the machine. Explicitly approve provider, data scope, retention and access. Use local inference if source cannot leave the trusted environment. |
| Service logs, telemetry, support bundles, backups and infrastructure snapshots | Record bounded metadata only. Restrict access, retention, exports and restoring snapshots. Audit third-party destinations. |
| SSH/SFTP, alternate keys, ordinary Git permissions, administrator access and stolen sessions | Use independent accounts, MFA where supported, short-lived grants, forced commands, no alternate login path, access reviews and credential revocation. |
| Timing, selectable status codes, counters, repeated jobs and colluding users | Bound the response alphabet, reduce timing precision, rate-limit and cap aggregate information across jobs. High-assurance cases require human release review. |
| Gateway bugs, supply chain, sandbox escape and misconfiguration | Separate the source trust zone from the client gateway, pin dependencies, patch hosts, use independent enforcement, and fail closed when protections are unavailable. |

## Example workflow

1. The support agent submits a ticket and public acceptance criteria. Only
   the trusted scheduler selects a repository and a fixed revision.
2. A trusted controller prepares a private snapshot without Git credentials.
   The coding system may use an approved inference service. The execution
   environment cannot invoke that service directly or choose network targets.
3. Run edits, builds and tests in a disposable environment with no network or
   shared public storage. Keep all patches and unrestricted output private.
4. The controller publishes limited progress such as queued, running, awaiting
   review or rejected. It generates these statuses itself. No worker-written
   strings or arbitrary downloads cross the boundary.
5. An authorized reviewer inspects the full private diff and release impact.
   A separate publisher performs internal submission and release. The employee
   receives only approved notes and a reviewed build.

## Acceptance tests before employee access

Use a fabricated repository with unique canaries and controlled test sinks.
Never use real source for leakage tests. Exercise direct protocol calls,
file selection, old sessions, denied tool requests, generated code, builds,
downloads, cross-user isolation and restarts. Verify attempted outbound
connections cannot reach the test sink, even from spawned build processes.
Inspect client-visible events, files, logs and cumulative output for canaries.
Test the publisher against unapproved destinations and revisions. Repeat
after CLI, Desktop, policy or infrastructure changes. A passing canary test
is evidence for that case only.

## References

The [Codex App Server protocol](https://developers.openai.com/codex/app-server/)
describes file and process APIs. Linux documents the limits of
[Landlock](https://docs.kernel.org/userspace-api/landlock.html) and
[network namespaces](https://man7.org/linux/man-pages/man7/network_namespaces.7.html).
See also [OWASP on excessive agency](https://genai.owasp.org/llmrisk/llm062025-excessive-agency/)
and [GitHub Actions secure use](https://docs.github.com/en/actions/reference/security/secure-use).
