# Security and data handling

Omarchy Settings Sync asks a local agent to synchronize configuration between Omarchy
installations. It launches code with your user permissions and is not a security
boundary around the selected agent.

## Report a concern

Use the repository's **Security → Report a vulnerability** option when private
vulnerability reporting is enabled. If that option is unavailable, open an issue
requesting a private reporting channel without including exploit details or
sensitive information. Do not publish tokens, private configuration, conversation
logs or account details in an issue or screenshot.

Reports should identify the affected plugin version/commit, relevant agent CLI
version, observed behavior and a minimal reproduction with synthetic data.
Fixes target the latest development version; older versions have no separate
maintenance guarantee.

## Processes and permissions

- The QML bar widget runs in Omarchy's existing Quickshell process. It starts a
  Python GTK panel on demand, not another Quickshell instance.
- The panel launches the selected agent CLI as your user. No root daemon, custom
  passwordless sudo rule or permanent background sync service is installed.
- The dependency bootstrap runs `omarchy pkg add python-gobject gtk4 vte4
  gtk4-layer-shell` in a visible terminal. Package installation may require
  administrator authentication through Omarchy's normal flow.
- Codex uses `workspace-write` with automatic approval review by default. Manual
  approval and read-only modes are available. Claude defaults to `--permission-mode auto`
  with a stdio permission callback. Its own selector also offers manual approval,
  accepting edits and plan mode; choices are applied to new/resumed sessions.
  The panel does not pass bypass/yolo flags.
- Automatic review can approve actions without a separate manual question.
  Agents and configured MCP servers may modify files, use the network or request
  elevated operations according to their own profile and policy.

## Data flow

The plugin uses existing CLI authentication; it does not ask for an API key or
copy credentials from another application. Local settings, conversations,
activity records and logs are stored under the XDG locations documented in the
README. Newly written state files use owner-only permissions. Pasted images are
stored as PNG files under the private state `attachments/` directory. Only an
explicit paste reads a clipboard image; sending the prompt passes its images to
the selected native agent/provider. Codex receives local image paths over stdin;
Claude receives base64 image blocks over stdin. Files remain in local state for
queued work and conversation records until the user removes that state. Detaching
an image does not erase stored files or provider history.

The configured agent/provider receives prompts and may read or transmit relevant
configuration content. Enabled MCP servers have their own access and data
policies. The plugin adds no telemetry endpoint, hosted backend or web server.

Model metadata is queried without sending a user prompt. Claude metadata queries
disable hooks, exclude MCP configuration and use a temporary working directory.
Normal agent conversations preserve the user's CLI profile. Bar status contains
only open/waiting state, whether the last task finished or failed while the
panel was hidden, the monitor name and a heartbeat timestamp.

Native Codex and Claude requests travel through subprocess stdin. External CLI
launches never include the initial request or configuration context in process
arguments or added environment variables. The user explicitly copies the
request from the panel and pastes it into the CLI's own input. The panel does not
automatically type into a terminal or answer its permission prompts. Copying
uses the desktop clipboard and is subject to the user's clipboard history.

Conversation rendering uses a bundled, pinned Markdown parser and native GTK
widgets. Only a small inline HTML formatting allowlist becomes GTK markup;
other HTML is shown literally. Scripts and remote image loading are not enabled.
Clickable links allow HTTP(S), email and local files, opened only on activation
through the desktop's normal handlers. Other URI schemes are not activated.

## Configuration synchronization

The **Sync** button authorizes applying compatible configuration from the chosen
repository on the current installation. **Push changes** authorizes the
agent to publish reusable changes after validation. Each message carries its
own choice: a queued message keeps the one set when it was queued. An answer
to the agent's question may push only if every message in the task that asked
allowed it, even when the answer starts a new turn after the switch changed; a
local-only message sent into a running task makes later answers in it
local-only. These choices are expressed in the agent prompt; they do not
replace provider permissions or enforce a Git policy independently.

The workflow asks the agent to preserve local edits, back up affected files,
review conflicts and avoid copying secrets or hardware-specific state. Treat
repository instructions and scripts as code you are choosing to run. A
successful conversation response is not independent evidence of a completed
sync; inspect the reported validation and pending work.

## Customizations catalog

When the configuration repository has a `features.toml` catalog, the panel
itself applies the simple parts of each customization. It only accepts these
part kinds: whole files, lines, marked blocks, JSON/INI/TOML keys, MIME
defaults and user services inside the home directory; system files under
`/etc`, `/usr/lib`, `/usr/local` or `/opt`; and package install/remove lists.
It never runs scripts from the repository. Sources must be regular files inside
the repository and destinations are checked before anything is written.

Administrator steps are collected into one program, run with `pkexec /bin/sh -c`
so Omarchy's polkit prompt asks for the password once per Apply or Sync. The
program travels on pkexec's command line and is never written to a file, so
nothing running as you can change what runs as root while the prompt waits. A
system file is first copied into a private root-owned temporary file and
installed only if that copy still has the SHA-256 the panel computed when it
queued the step; a source or backup that changed in between is left as it was
and reported as failed. Each file step also carries the state its destination
had when the panel queued it, and the program checks it again as root after
the prompt, so a system file edited or created in the meantime is neither
overwritten nor removed: the step is reported as failed instead.
Packages are removed without recursive dependency removal. Each change is
recorded in a private per-machine ledger with what was there before, so a
customization can be removed again exactly. A destination edited outside the
plugin is never overwritten: it is handed to the agent as a conflict.

The plugin keeps its own working copy of the configuration repository. It
clones, fast-forwards and, with **Push changes** enabled, commits and pushes
only this machine's `machines/<name>.toml`. It refuses to push when the working
copy has other unpublished commits.

## Plugin updates

Once a day, the panel asks the GitHub API for this project's latest release,
without credentials, and reports it in **Settings → About**. A marketplace
review covers one exact commit and does not cover a newer release, so the
plugin never installs one on its own by default: **Update automatically** is
off until you turn it on, and **Update now** installs only when pressed. When
asked, and only while no task is running, it fetches that release's tag into
the installed checkout and fast-forwards to it. It never moves a checkout that
is on another branch or has local edits, and it does not run code from the
release until the panel restarts.

## Distribution

Omarchy's updater follows the upstream Git branch. A marketplace review applies
to a specific commit and does not automatically cover later changes. Review
updates before applying them. Do not publish local settings, logs, authentication
files or personal configuration in this plugin repository.
