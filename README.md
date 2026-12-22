# Boxen

Boxen builds robust, isolated development environments on [Incus](https://linuxcontainers.org/incus/): full machines to work in yourself, alongside sealed environments for coding agents such as Claude Code, Codex, Grok Build and Hermes Agent.

Why Incus? Incus is the Linux Containers project's community fork of LXD, and its containers are built on LXC. These are open-source, battle-tested projects that have run production workloads for over a decade, and Boxen stands on their shoulders. Incus makes system containers. A Docker container usually runs a single process, but an Incus container boots a whole Linux system with systemd and its services, and it can run Docker itself. That makes it more fully featured than a Docker container: it's a development machine, not a wrapper around one program.

For kernel-level isolation, Boxen uses Incus's KVM virtual machines, which are its default. Each VM runs its own kernel, so anything that breaks out of the guest still has to get through the hypervisor. `--container` gives you a system container instead. [SANDBOX.md](SANDBOX.md) covers what each one stops and what it doesn't.

For the network, Boxen builds on [mitmproxy](https://mitmproxy.org), the open-source HTTP and TLS proxy that has been maintained for over a decade, and we stand on its shoulders too. Each environment reaches the internet only through its own proxy, which lets through only the hosts on its allowlist. Boxen adds checks of its own: an HTTPS connection has to name the host it asked for, and large uploads are counted. Boxen's allowlist started out on Stripe's [Smokescreen](https://github.com/stripe/smokescreen), whose policy format and decisions it keeps. See [Egress Allowlist](#egress-allowlist).

Why shell scripts? They introduce no dependencies, are ergonomic enough for simple systems administration tasks, and transparently convey their purpose.

## Contents

- [Prerequisites](#prerequisites)
- [Install](#install)
- [Quick Start](#quick-start)
- [Scripts](#scripts)
- [boxen.create Options](#boxencreate-options)
  - [What boxen.create does](#what-boxencreate-does)
  - [Coding Agents](#coding-agents)
  - [Optional Plugins](#optional-plugins)
- [The Development Workflow](#the-development-workflow)
  - [Getting work out](#getting-work-out)
  - [Daily Flow with tmux](#daily-flow-with-tmux)
  - [Templates](#templates)
  - [Virtual Machines](#virtual-machines)
  - [Tailscale](#tailscale)
  - [Expose Container Ports](#expose-container-ports)
  - [Snapshots](#snapshots)
  - [Network Isolation](#network-isolation)
  - [Egress Allowlist](#egress-allowlist)
  - [Networking: what the proxy sees, and its limits](NETWORKING.md)
- [The sandbox: what it stops, and what it doesn't](SANDBOX.md)
- [Runtime Management](#runtime-management)
- [Linux Gotchas](#linux-gotchas)
- [Tests](#tests)

## Prerequisites

- **Linux**: [Incus](https://linuxcontainers.org/incus/docs/main/installing/) installed and initialized (`incus admin init`)
- **macOS**: [Homebrew](https://brew.sh/) installed — `boxen.create` will automatically prompt to install Colima and the Incus CLI, then bootstrap a Colima VM with the Incus runtime. The VM mounts no folders from your Mac (with Colima 0.10.0 or later; an older one is warned about): instances get copies, never mounts, and Colima's default (your home directory, writable) would be within reach of anything that got out of a container. A profile made by an earlier bxn loses that mount the next time bxn starts it; while it's running, `bxn -c` warns about it
- `~/.local/bin` in your `PATH`
- `jq` — only for `bxn status` (preinstalled on macOS 15+; `sudo apt install jq` on Ubuntu)

> **Note:** Most of the work on Boxen so far has gone into Linux. macOS is supported but not well tested, so expect rough edges there, and please report what you find.

## Install

```bash
git clone <repo-url> boxen
cd boxen
./install_shortcuts
```

This symlinks the helper scripts into `~/.local/bin`.

It then offers to install [Chadmux](https://github.com/chadfennell/chadmux), Chad's tmux config, on your host (see [Daily Flow with tmux](#daily-flow-with-tmux)). The answer defaults to no. The question only appears when your host has no tmux config: an existing `~/.tmux.conf`, `~/.config/tmux`, or `$XDG_CONFIG_HOME/tmux` is never moved, replaced, or linked over. Pass `--chadmux` or `--no-chadmux` to decide without the prompt, and re-run `./install_shortcuts` to opt in later. Chadmux needs `git` and `tmux` on the host.

### The bxn skill for agents on the host

The bxn skill teaches Claude Code and Codex running on your host how to use bxn: creating and deleting boxes, opening hosts on their allowlists, serving ports, and what can reach what, including which steps (secrets, prompts, anything that widens access) it should leave to you. It ships as a plugin from this repository, for both agents. Agents inside a box can't run bxn, so it's for the host only.

`./install_shortcuts` offers to install it when Claude Code or Codex is on your host without it. The answer defaults to no. Pass `--bxn-skill` or `--no-bxn-skill` to decide without the prompt, and re-run `./install_shortcuts` to opt in later.

To install it yourself instead, in Claude Code:

```
/plugin install bxn --marketplace MixTapeSoftware/bxn
```

If your Claude Code doesn't accept `--marketplace`, add the marketplace first: `/plugin marketplace add MixTapeSoftware/bxn`, then `/plugin install bxn@bxn`. In Codex:

```bash
codex plugin marketplace add MixTapeSoftware/bxn
codex plugin add bxn@bxn
```

To pull a new version into Claude Code, refresh the marketplace, then the plugin: `claude plugin marketplace update bxn`, then `claude plugin update bxn@bxn`, and restart Claude Code. Turning on auto-update for the marketplace in `/plugin` does both for you. In Codex, run `codex plugin marketplace upgrade bxn`.

## Quick Start

```bash
# Create a VM (--container for a system container) with a copy of the
# current directory in /workspace and one coding agent. It's named
# AGENT-PROJECT, here claude-my-project.
bxn -c my-project --agent claude
# Or: --agent codex, --agent grok, --agent hermes, or --agent shell for none

# Open a shell: the project alone finds it
bxn my-project

# Start the agent
bxn my-project claude
```

## Scripts

| Script | Alias | Purpose |
|---|---|---|
| `bxn` | — | Unified CLI (shell, init, network, update, status) |
| `boxen.create` | `bxnc` | Create and provision a container |
| `boxen.shell` | — | Open a login shell (or run a command) in a container |
| `boxen.network` | `bxnn` | Manage port proxy devices |
| `boxen.macos.setup` | — | Bootstrap Colima + Incus on macOS (called automatically by `boxen.create`) |
| `bxn.new-plugin` | — | Scaffold a new plugin file from a template (also `bxn new-plugin`) |
| `bxn.plugins` | — | Where the optional plugins come from; show, update, set (also `bxn plugins`) |
| `install_shortcuts` | — | Symlink helpers and aliases into `~/.local/bin`; optionally install Chadmux and the bxn skill on the host |
| `chadmux.host` | — | Install Chadmux on the host (called by `install_shortcuts`) |

### bxn — Unified CLI

`bxn` is the main entrypoint. It routes to the underlying scripts:

```bash
bxn my-project                        # Shell into container (default)
bxn -s my-project                     # Shell (explicit)
bxn -s my-project mix test            # Run a command in container
bxn -s my-project "mix test | tail"   # One quoted string runs as a shell line
bxn -c my-project                     # Create a new VM
bxn -c my-project --container         # Create a system container instead
bxn -c --template base-dev            # Save a reusable template named base-dev
bxn -c my-project --from base-dev     # Create from template
bxn create my-project https://github.com/OWNER/REPO   # Create with that repository cloned in
bxn -n my-project 4000 3241           # Proxy ports 4000 and 3241 to localhost
bxn -n my-project 4000:8080           # Host 4000 -> container 8080
bxn -n my-project -b 10.0.0.5 4000   # Proxy on a specific address (e.g. Tailscale IP for remote access)
bxn -n my-project -l                  # List active proxies
bxn -n my-project -r 4000            # Remove proxy for port 4000
bxn -n my-project -r all             # Remove all proxies
bxn -u my-project                     # Update packages in a container
bxn -ua                               # Update all boxen containers
bxn                                   # Live view of all instances (same as bxn status)
bxn status                            # Live view of all instances; space starts/stops one, S force-stops it, D deletes it (asks first)
bxn status --once                     # Print the status table once
bxn rm my-project                     # Delete a container (asks first if it holds unpushed work)
bxn rm --force my-project             # Delete it without checking
bxn doctor                            # Check what would stop a create or start
bxn plugins                           # Where the optional plugins come from, and what the next build offers
bxn plugins update                    # Fetch a repository of plugins again
bxn plugins set my-org/boxen-plugins  # Take the optional plugins from there at every build (builtin: this repo's)
bxn cron install                      # Install 7pm daily update cron
bxn cron install 3                    # Install 3am daily update cron
bxn cron status                       # Show current cron schedule
bxn cron remove                       # Remove the update cron
```

The individual scripts and aliases (`bxnc`, `bxnn`) still work directly.

`bxn status` lists every instance with its state, type, CPU, memory, disk, and IPv4 addresses. Instances created by `boxen.create` appear first under "Boxen instances", and everything else follows under "Other Incus instances". Running instances are marked `●`, frozen `◐`, and stopped `○`, and the type column reads `CT` for a container or `VM` for a virtual machine. CPU is a share of the whole host, so an instance keeping one core busy on an 8-CPU host reads 12.5%. Memory is shown against the instance's own memory limit when it has one (every VM does, and the `boxen` profile gives containers one), else against the host's total memory, as it also is when the limit is more than the host has. Disk is shown against the root disk size when one is set.

![bxn status live view in two panels: Boxen instances on the left with CPU and memory and a lock beside the allowlisted ones; on the right the selected container's Network tab, listing the hosts it tried to reach with the decision, hits and last time for each: one blocked, four allowed. Below, the count of running instances and the keys: j/k select, a allow here, A allow everywhere, m mode, h/l tabs, tab list, q quit](.github/images/boxen-status.png)

In a terminal, `bxn status` is a live view that refreshes every second. On a terminal at least 100 columns wide it has two panels: the instances on the left, with name, CPU, and memory, and the highlighted instance's details on the right. The details add the image, profiles, and when the instance was created and last started. A container on an [egress allowlist](#egress-allowlist) also has Network and Rules tabs there; the screenshot shows Network. A narrower terminal shows the table, and `Enter` opens the details full screen.

| Key | Action |
|---|---|
| `↑` / `↓` or `k` / `j` | Move the highlighted row, or scroll the details while they have the keys |
| `Tab` | Move the keys between the list and the details |
| `Enter` | Give the keys to the details; on a narrow terminal, open them full screen |
| `space` | Stop the highlighted instance if it is running, otherwise start it |
| `D` | Delete the highlighted instance, after a `y`/`n` question; any other key cancels. Instances bxn didn't create and the egress container are refused. A running container with work that isn't pushed isn't deleted; the message says what it found, and `bxn rm --force` deletes it anyway |
| `Esc` | Back to the list from the details, otherwise quit |
| `q` | Quit |

Start, stop and delete run in the background, and the result appears below the table. `S` force-stops the selected instance (`incus stop --force`) for when a stop hangs: it's the one action still allowed while that instance's graceful stop is pending, and it waits like the others while anything else is. When output is piped, or with `--once`, it prints the table once instead. `bxn` with no command opens the same live view; when it isn't attached to a terminal, or jq is missing, it prints help instead. Subcommand names win over container names, so a container named `status` (or `cron`) is opened with `bxn -s status`.

## boxen.create Options

```
Usage: boxen.create [OPTIONS] <project> [<github-url>]

Options:
  -p, --path PATH           Host directory to copy in (default: current directory)
  -w, --workspace PATH      Where the copy goes in the container (default: /workspace)
  -f, --from TEMPLATE       Launch from a saved template (shorthand for --image incus-init/TEMPLATE)
  -i, --image IMAGE         Base image override (default: images:ubuntu/24.04);
                            incus-init/NAME is a template, as --from NAME
  -t, --template            Save container as a reusable local template (empty workspace)
  --<plugin>                Pre-select a plugin (e.g. --1pass, --gh-token)
  --agent NAME              The coding agent: claude, codex, grok, hermes, or shell for none
  --name NAME               Use NAME exactly, instead of AGENT-PROJECT
  --vm                      Provision a KVM virtual machine (the default)
  --container               Provision a system container instead of a VM
  --no-copy                 Start with an empty workspace instead of copying the host directory
  --insecure-network        Use the default bridge: no isolation from other instances or the host
  --egress MODE             Internet allowlist: enforce (default), report or off
  --egress-container NAME   Run the container's proxy in bxn-egress-NAME
  --plugins SOURCE          Take the optional plugins from a GitHub repository
                            (owner/repo[#ref]), a git URL, or a directory, in
                            place of ours; the agents stay. "builtin" is ours
  --memory SIZE             Memory limit, e.g. 8GiB (default: the boxen profile's
                            4GiB for a VM, 6GB for a container; a selected plugin
                            can raise it). Refused when the host can't back it
  --vm-disk SIZE            VM root disk size (default: 20GiB)
  --vm-memory SIZE          Same as --memory
  --vm-cpus N               VM vCPUs (default: 4)
  --colima-cpus N           Colima VM CPUs (default: 4, macOS only)
  --colima-memory N         Colima VM memory in GB (default: 8, macOS only)
  --colima-disk N           Colima VM disk in GB (default: 100, macOS only)
  --dry-run                 Show what would be done without doing it
```

### What boxen.create does

1. Launches an Ubuntu 24.04 KVM virtual machine (override with `--image`): 20GiB disk, 4GiB memory, 4 vCPUs (see [Virtual Machines](#virtual-machines)). With `--container` it's a system container with the `boxen` profile instead: no nesting, unprivileged, isolated idmap, 6GB / 4 CPU limits. Either way it joins the `boxenbr0` bridge, isolated from other instances and the host (see [Network Isolation](#network-isolation))
2. Installs build tools, dev libraries, Python, and Node.js
3. Creates a user matching your host UID/GID (no sudo by default; use `bxn shell --with-sudo` for interactive sessions), with your git identity: the `user.name` and `user.email` git would use in the folder you're copying, so a repository's own identity or an `includeIf` for its path (a work email for `~/work`) carries over, else your global one. With none on the host it asks; a template carries no one's
4. Copies your current directory into `/workspace`, `.git` and uncommitted work included, owned by your user. Nothing on the host is mounted (see [Getting work out](#getting-work-out)). Given a repository's URL, it clones that instead (see [Starting from a GitHub repository](#starting-from-a-github-repository))
5. Installs [mise](https://mise.jdx.dev/) (runtime version manager) and [Oh My Zsh](https://ohmyz.sh/)
6. Presents a picker for the coding agent, then one for optional plugins (see below)

### Starting from a GitHub repository

```bash
bxn create my-project https://github.com/OWNER/REPO
```

The workspace is a clone of the repository, made inside the container, and nothing is copied from the host: the same as `--no-copy`, then `git clone`. The page's address, the HTTPS clone URL and the SSH one (`git@github.com:OWNER/REPO.git`) all work, and all clone over HTTPS, the only way out under the [egress allowlist](#egress-allowlist). Only github.com repositories are taken.

The GitHub Auth plugin is selected for you, since its token is what clones a private repository (and pushes to any). It asks for the token as usual. For a public repository you only read, untick it in the picker; with `--no-tui` there is no picker, so the token is always asked for. The clone runs last, after the plugins, and the repository's mise config is installed from like a copied one's.

A clone that fails (a typo in the URL, a token without access to the repository) doesn't undo the build: the container is ready with an empty workspace, and the build says how to clone again once the cause is fixed. `--path` and `--template` can't be combined with a URL.

### Default Packages

Every container is provisioned with the following packages before any optional plugins are selected:

| Category | Packages |
|---|---|
| Core | bash, curl, git, wget, sudo, unzip, tmux, zsh |
| Build tools | build-essential, pkg-config, autoconf, automake, bison, cmake |
| Dev libraries | libssl-dev, libreadline-dev, libyaml-dev, libsqlite3-dev, libffi-dev, libncurses-dev, zlib1g-dev, and more |
| Runtimes | python3, python3-dev, python3-pip, python3-venv, nodejs, npm |
| Utilities | gpg, ca-certificates, psmisc, fontconfig, fzf, bat |
| Tools | [mise](https://mise.jdx.dev/) (runtime version manager), [Oh My Zsh](https://ohmyz.sh/) (with zsh-autosuggestions), [GitHub CLI](https://cli.github.com/) with [gh stack](https://github.com/github/gh-stack) (GitHub stacked PRs) |

### Coding Agents

A container has one coding agent, or none: agents sharing one copy of the
code would work over each other. Pick it in the agent picker, which comes
before the plugin picker and starts on "Shell (no agent)", or pass
`--agent NAME` (`--agent shell` for none). Choosing two is refused.

```bash
bxn -c web --agent claude          # claude-web
bxn -c web --agent claude          # claude-web-1, a second agent on its own copy
bxn -c web --agent codex           # codex-web
bxn -c web --agent shell           # shell-web, for tests, git and servers
bxn -c --from web-base web --agent grok
```

**Names.** A container is named `AGENT-PROJECT`. When the name is taken, the
new container is numbered: `-1`, then `-2`. `--name NAME` uses a name exactly,
and a template (`-t`) keeps the name you give it, since it becomes the image
`incus-init/NAME`. Containers made before Boxen dropped the handle from names
(`chad-claude-web`) keep their names; `~/.config/boxen/handle` is no longer
read.

Every container is labelled `user.boxen=1`, with `user.boxen.agent` and
`user.boxen.project`, so `incus list user.boxen=1` lists them. Commands that
take a container accept the project alone when that finds exactly one: `bxn web`,
`bxn -n web 3000`, `bxn egress log web`. Add the number for a numbered copy:
`bxn web-1`. When the name finds a container and its numbered copies, they take
the one without a number and name the others; `bxn rm` refuses instead, so it
never deletes a container you didn't name. With any other mix, such as two
agents' containers for one project, they list them and ask you to name one. For
a container named with a handle, `AGENT-PROJECT` finds it too: `bxn claude-web`
opens `chad-claude-web`. A build ends with the short name that opens the new
container, under its full one: `bxn web`, or `bxn web-1` for a numbered copy,
and none when another agent has a container for the project. It's the one that
works when the build finishes; a container added later for the same project can
make it mean both.
A container built with `--name`, and a template, have only the name they were
given.

| Agent | Selection | Command inside the instance |
|---|---|---|
| Claude Code | `--agent claude` or `--claude` | `claude` |
| Codex | `--agent codex` or `--codex` | `codex` |
| [Grok Build](https://docs.x.ai/build/overview) | `--agent grok`, `--grok`, or `--grokbot` | `grok` |
| [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) | `--agent hermes` or `--hermes` | `hermes` |

Here, the `grokbot` alias selects xAI's local **Grok Build** coding CLI. xAI's
cloud **Grok Bot** service is a separate product and is not installed in Incus.
`--agent grokbot` is accepted too. With `--no-tui` and no agent named, the
container is a shell (no agent).

Agent installers never rely on sudo inside the instance: system dependencies
are provisioned from the host, and agent executables are installed for the instance user. The
completion summary prints launch commands for each selected agent that installed
successfully. Sign in inside the instance using the agent's own login flow; for
headless Grok login, run `bxn project-grok 'grok login --device-auth'`.

Hermes Agent's installer runs without its setup wizard, which needs a terminal.
The build ends by saying how to run it: `bxn <container> hermes setup` picks the
provider and model and signs in. Under an [egress allowlist](#egress-allowlist),
the container may reach Nous Portal (`portal.nousresearch.com`,
`inference-api.nousresearch.com`) and Hermes's documentation and download
mirror; OpenAI's and Anthropic's hosts are in the baseline, and any other
provider needs a `bxn egress allow`. The build leaves out Hermes's browser and
its computer-use driver; `hermes pm install chromium` adds the browser.

For shell scripts, set `BOXEN_CONTAINER` to a default instance for `boxen.shell`.
Explicit instance arguments take precedence. `CLAUDE_CONTAINER` remains a
fallback for existing scripts.

This repository's shared instructions are in `AGENTS.md`. Its shared skills
live in `.agents/skills`, with `.claude/skills` and `.grok/skills` symlinks for
native discovery. `CLAUDE.md` imports the same shared instructions.

### Optional Plugins

The TUI lets you pick from optional plugins during container creation. Plugins are standalone scripts that the TUI discovers automatically from two locations:

- **Built-in:** `plugins/` (in this repo), or a [plugin source](#plugins-from-a-repository) of your own in its place
- **User:** `~/.local/share/boxen/plugins/` (or `$XDG_DATA_HOME/boxen/plugins/`)

Both directories are merged; on a `PLUGIN_ID` collision, the user plugin overrides the built-in. The TUI and install order are sorted A-Z by plugin name.

**Included plugins:**

| Plugin | Description |
|---|---|
| [1Password CLI](https://developer.1password.com/docs/cli/) | Password manager CLI |
| [Chadmux](https://github.com/chadfennell/chadmux) | Chad's tmux config, Incus pane labels, and TPM plugins |
| [Chromium / Playwright](https://playwright.dev/) | Headless browser for testing |
| [Claude Code](https://docs.anthropic.com/en/docs/claude-code) | AI coding assistant |
| [Codex](https://github.com/openai/codex) | OpenAI coding agent |
| [Grok Build](https://docs.x.ai/build/overview) | xAI coding agent |
| [Hermes Agent](https://hermes-agent.nousresearch.com/docs/) | Nous Research's agent, for any model provider |
| [cubic](https://www.cubic.dev/) | AI code review CLI |
| [Docker](https://www.docker.com/) | Container runtime & compose. Off by default: the `docker` group is root inside the container (`--docker`) |
| [Fly CLI](https://fly.io/docs/flyctl/) | `flyctl` (and `fly`), the command line for Fly.io. Opt-in (`--fly`); a pinned release binary in `~/.local/bin` |
| [fzf](https://github.com/junegunn/fzf) + [bat](https://github.com/sharkdp/bat) | Interactive search & file preview |
| [GitHub Auth](https://cli.github.com/) | GitHub token & git credentials (the git identity is set for every container, with or without it) |
| [Glow](https://github.com/charmbracelet/glow) | Terminal markdown viewer |
| [just](https://github.com/casey/just) | Command runner for project tasks |
| [lazygit](https://github.com/jesseduffield/lazygit) | Terminal UI for git. Opt-in (`--lazygit`); a pinned release binary in `~/.local/bin` |
| [Matt Pocock Skills](https://github.com/mattpocock/skills) | Engineering and productivity skills for Claude Code, Codex, and Grok |
| [MixTape Botfight](https://github.com/MixTapeSoftware/botfight) | MixTape Software's unattended PR loop, installed as a Claude Code and Codex plugin (`--botfight`) |
| [mermaid-ascii](https://github.com/AlexanderGrooff/mermaid-ascii) | Render mermaid diagrams as ASCII art |
| [Obsidian Headless](https://obsidian.md/help/headless) | Obsidian Sync and Publish from the command line (`ob`). Opt-in (`--obsidian`) |
| [open-spdd](https://github.com/gszhangwei/open-spdd) | Spec-prompt-driven development framework |
| [rtk](https://github.com/rtk-ai/rtk) | High-performance CLI proxy that reduces LLM token consumption by 60-90% |
| [Tailscale](https://tailscale.com/) | Tailscale VPN client inside the container |
| [VibeWise](https://github.com/nykooi1/vibe-wise) | Claude Code plugin from Anthropic's plugin directory: learn to build while Claude writes the code (`/vibe-wise:learn`). Opt-in (`--vibe-wise`); needs the Claude Code agent |
| Tailscale + Supabase serve | Preset `tailscale serve` map for app + Supabase ports (443→3000, 4410→3010, 4431→3001, 5432→54321, 5433→54323, 5434→54324, 8443→8000); auto-selects Tailscale |

Skip the TUI with `--no-tui` to use defaults, or pre-select plugins via CLI flags (`--1pass`, `--gh-token`, `--docker`). Without a terminal (cron, CI, input from a pipe) there are no pickers either: the defaults are taken, as with `--no-tui`.

Chadmux clones the `main` branch into `~/.config/tmux` and links `~/.tmux.conf` to the repo's config. To get newer config changes inside a container, run `git -C ~/.config/tmux pull --ff-only`, then reload with prefix + r.

Installation preserves an existing config directory or unrelated Git checkout in a sibling `tmux.backup.*` directory after the download succeeds. An existing legacy `~/.tmux.conf` is also preserved in a sibling `.tmux.conf.backup.*` directory before linking the new config. Only a checkout with the Chadmux upstream as its origin is updated in place.

Matt Pocock Skills is opt-in: tick it in the menu or pass `--matt-pocock-skills`. It installs the full collection, from the repository's main branch, globally for the instance user. Codex and Grok discover the shared `~/.agents/skills` directory, and Claude Code receives its own discovery links, so the same collection is available in every project. Run `/setup-matt-pocock-skills` in your agent once per repo to configure the issue tracker, triage labels, and doc locations.

VibeWise is a third-party plugin (by Noah Kim) that Anthropic's plugin directory lists. It does nothing until you run `/vibe-wise:learn`, which switches Claude into learning-first mode: you lead the design, and Claude explains and writes the agreed code. Its session hook only points Claude at a project's `.vibe-wise/` notes when they exist. Update it with `claude plugin update vibe-wise@anthropic-plugin-directory`.

MixTape Botfight is opt-in too (`--botfight`; the older `--mixtape-skills` still works). It installs botfight as a plugin, from the marketplace in its repository, into each of Claude Code and Codex the container has: `claude plugin install botfight --marketplace MixTapeSoftware/botfight`, and `codex plugin marketplace add MixTapeSoftware/botfight` then `codex plugin add botfight@botfight`. A container with neither agent can't have it, and the build says so. `/botfight` is then available in every project. To get a newer version, run `claude plugin marketplace update botfight` or `codex plugin marketplace upgrade botfight`.

Obsidian Headless is opt-in: tick it in the menu or pass `--obsidian`. It installs Obsidian's `ob` CLI for the instance user on a Node 22 of its own, since `ob` needs 22 or later and the container's Node is 18. Nothing is logged in at build, which ends by saying how to: `bxn my-project ob login` from the host, or `ob login` in a shell in the container. It asks for the account's email, password and 2FA code; type them, since it doesn't take a pasted line that ends in a newline. Then `ob sync-setup --vault "My Vault"` and `ob sync` in the vault's folder (`ob sync --continuous` keeps it in step). Every `ob` command runs from the host the same way, in the workspace: `bxn my-project ob sync --path notes`. Under the [egress allowlist](#egress-allowlist) `ob` reaches `*.obsidian.md`: Obsidian's API, Publish, and the Sync server a vault is assigned to, which is where that vault's notes go. The shipped baseline lists those hosts and `obsidian.md`, marked `upload:`: once you approve that update with `bxn egress refresh`, every allowlisted container can reach them, so anything in one can send data to an Obsidian account. Until then only a container built with the plugin can, since the plugin adds `*.obsidian.md` to its own container.

Fly CLI is opt-in: tick it in the menu or pass `--fly` (or `--flyctl`). It installs a pinned `flyctl` release, checked against its checksum, into `~/.local/bin`, with `fly` linked to it. flyctl updates itself only when it lives under `~/.fly`, so this one stays at the pinned version until a rebuild with a newer bxn. Nothing is logged in at build, which ends by saying how to: `bxn my-project fly auth login` from the host, which prints a URL to open in your browser. Under the [egress allowlist](#egress-allowlist) the plugin adds the hosts flyctl needs to its own container: `api.fly.io` (the API and the login), `api.machines.dev` (the Machines API), `registry.fly.io` (where deploys push images) and `api.depot.dev` (the Depot builders `fly deploy` uses by default). Each takes data from any Fly account, so anything in the container can send data to one. The build machine Depot assigns and the WireGuard gateways that `fly ssh console` and `fly proxy` use are named by Fly's API when it's asked, so they aren't listed: if one is refused, `bxn egress log` names it, and `bxn egress allow` adds it. flyctl's usage reporting (`flyctl-metrics.fly.dev`) isn't listed either, and flyctl works without it.

### Plugins from a Repository

The optional plugins can come from a repository of your own instead of this one's `plugins/`: a team's set of tools, in the same format, kept where the team keeps things. The coding agents are not optional and stay whatever the source holds, so every container still gets its pick of Claude Code, Codex, Grok and Hermes.

```bash
bxn -c my-project --plugins my-org/boxen-plugins          # a GitHub repository
bxn -c my-project --plugins my-org/boxen-plugins#v2       # at a branch, tag or commit
bxn -c my-project --plugins git@gitlab.example.com:tools/plugins.git
bxn -c my-project --plugins ~/src/boxen-plugins           # a directory, used as it is
bxn -c my-project --plugins builtin                       # this repository's, whatever is configured
```

The first `bxn -c` on a terminal, with nothing configured, asks: Boxen's built-in plugins, or a repository of your own, fetched on the spot so a typo shows then. The answer is saved and it isn't asked again; `--plugins`, `--no-tui`, `--dry-run` and a pipe skip the question and take what's configured, else the built-in ones. To change it later, run `bxn plugins set my-org/boxen-plugins` (it fetches first, so a mistake shows now), or put the same value on one line in `~/.config/boxen/plugins-source`, or set `BOXEN_PLUGINS_SOURCE`; `--plugins` beats the variable, which beats the file. `bxn plugins` (or `bxn plugins show`) says where the optional plugins come from, the commit a repository is at on this host, and what the next build offers; `bxn plugins update` fetches the repository again without building; `bxn plugins set builtin` goes back to this repository's. `bxn status` shows a container's source in its details, and `bxn doctor` checks that the configured source can be read. The repository's plugins are its `plugins/*.sh` if it has that directory, else the `*.sh` files at its top level. Each build clones it on the host, into `~/.local/share/boxen/plugin-sources/`, with your own git and credentials, so a private repository works where `git clone` would, and fetches the ref again, so an unpinned source follows its branch; when the fetch fails, the build goes on with the copy from last time and says so, unless the source is pinned (`#tag` or `#commit`) and that copy was fetched for a different ref: then the build stops rather than run code you didn't pin. The build and `--dry-run` name the source and the commit, and the container records them in `user.boxen.plugins.source` and `user.boxen.plugins.commit`; a user or token in an `https://` URL is left out of both. Your own `~/.local/share/boxen/plugins/` still layers on top, overriding by `PLUGIN_ID`.

A plugin runs on your host as you, with root in the container, so a source is as trusted as this repository: pin a commit (`owner/repo#<sha>`) when that's a concern.

### Adding Custom Plugins

Fastest path — generate a stub:

```bash
bxn new-plugin my-tool
```

This writes `~/.local/share/boxen/plugins/50-my-tool.sh` and opens it in `$EDITOR`. Use `--builtin` to write to the in-repo `plugins/` dir instead. See `bxn new-plugin --help` for all options.

Or write one by hand. Drop a `.sh` file in either `plugins/` (built-in, in-tree) or `~/.local/share/boxen/plugins/` (user-local, survives reinstall). Each file defines a simple contract:

```bash
# 50-my-tool.sh
PLUGIN_ID="my-tool"
PLUGIN_NAME="My Tool"
PLUGIN_DESC="Does something useful"
PLUGIN_DEFAULT=0                   # 0=off by default, 1=on

plugin_is_installed() {
  incus exec "$CONTAINER_NAME" -- command -v my-tool &>/dev/null
}

plugin_install() {
  log "Installing My Tool..."
  incus exec "$CONTAINER_NAME" -- sh -c 'curl -fsSL ... | sh'
}
```

Optional extras:
- `PLUGIN_GROUP="Build & run"` — the heading the plugin picker lists it under. Boxen's groups come first, in this order: Agent add-ons, Build & run, Terminal & editor, Notes & docs, Access & networking. A group of your own comes after them (A-Z), and a plugin with no group comes last, under Other. When no plugin names a group, the picker shows no headings
- `PLUGIN_AGENT_COMMAND="my-agent"` — identifies a coding agent; enables `--agent my-agent` and launch guidance
- `PLUGIN_CLI_FLAGS="--my-tool"` — adds a CLI flag to pre-select without the TUI
- `PLUGIN_NEEDS_PROMPT=1` + `plugin_prompt()` — collect user input before install. The install hooks themselves run with stdin from `/dev/null`, so Ctrl-C stops the build rather than only the command inside the container; a hook that exits 130 stops it too
- `PLUGIN_LOGIN_COMMAND="my-tool login"` — the command that logs the tool in, for a login the user has to do themselves; the build ends by saying how to run it from the host (`bxn <container> my-tool login`)
- `PLUGIN_RUN_ON_LAUNCH=1` + `plugin_on_launch()` — re-run setup when launching from a template (for symlinks, config that doesn't survive snapshots)
- `PLUGIN_EGRESS_ALLOW="host *.example.com"` — hosts the plugin needs under the [egress allowlist](#egress-allowlist), recorded on the container when it's created
- `PLUGIN_PHASE=open|locked` — when it installs under an allowlist: `open`, before the container is locked, or `locked`, after, with the workspace. Plugins that prompt (they usually take a credential) default to `locked`, others to `open`
- `PLUGIN_REQUIRES="other-id ..."` — auto-select these plugins whenever this one is selected (single level: a required plugin's own requirements aren't chased)
- `PLUGIN_MIN_MEMORY="8GiB"` — the instance gets at least this much memory when the plugin is selected, unless `--memory` asks for more. The build is refused if the host can't back it with 2GiB to spare. The Supabase serve plugin sets 8GiB for the local Supabase stack
- `plugin_proxy()` — for a tool that ignores `HTTP_PROXY`/`HTTPS_PROXY` and keeps proxy settings in its own file. Called when the container is locked behind the egress proxy with `PROXY_URL` and `PROXY_NO_PROXY` set, and with an empty `PROXY_URL` when a template launches without an allowlist, to remove them. Runs for every installed plugin, selected or not. Docker's plugin is the example

**Overriding a built-in:** define a plugin in your user dir with the same `PLUGIN_ID` as a built-in. You'll see a `[!] Plugin 'foo' from ... overrides ...` warning at discovery time.

#### How discovery works

Plugin files are sourced in a **separate bash process** to safely extract metadata without executing install logic. The metadata (ID, name, description, default, CLI flags) is stashed into parallel arrays that the TUI and arg parser use. `plugins/` (or, with a plugin source, its agents and the source's plugins) and `~/.local/share/boxen/plugins/` are scanned; entries are then sorted A-Z by `PLUGIN_NAME` (case-insensitive), which is the install order. The picker shows them by group (`PLUGIN_GROUP`), A-Z within each; that changes only what you see, not the order they install in. During install, each plugin file is sourced into the main process so its functions have access to globals like `$CONTAINER_NAME` and `$HOST_USER`.

## The Development Workflow

Each container gets its own copy of the directory you create it from, `.git` and uncommitted work included. Nothing on the host is mounted into it, so the container can do what it likes to its copy and the host only sees work that leaves through git (see [Getting work out](#getting-work-out)).

Containers have no sudo by default, which takes away an AI agent's easiest route to root. It does not rule escalation out. The Docker plugin (`--docker`, off by default) puts the user in the `docker` group, which is as good as root inside the container. And anything running as your user can edit your shell startup files, which a later `--with-sudo` session will run. Treat the container as the boundary; [SANDBOX.md](SANDBOX.md) lists what it doesn't stop. Use `bxn shell --with-sudo` when you need to install packages interactively:

```mermaid
graph LR
    H["Host checkout"] -- "copied at bxn -c" --> A["Agent container"]
    H -- "copied at bxn -c" --> D["Dev container"]
    A -- "git push" --> R["Git remote"]
    D -- "git push" --> R
    R -- "git fetch" --> H
```

```bash
# Agent container — no credentials
bxn -c project --agent claude                      # claude-project

# Dev container — with credentials
bxn -c project --agent shell --1pass --gh-token    # shell-project

# Shell in with temporary sudo to install something
bxn shell --with-sudo shell-project

# Save as reusable template, then spin up new containers instantly
bxn -c --template project-base
bxn -c --from project-base project --agent claude  # claude-project-1
```

Each container works on its own copy. Work moves between containers, and back to the host, through git.

### Getting work out

Commit inside the container and push a branch. For git there to reach GitHub, pass `--gh-token` when you create the container. Then fetch the branch on the host and read it before you run anything:

```bash
git fetch origin
git diff main..origin/<branch>
```

A fetch brings commits, never the container's git config or hooks. The commits can still change anything in the tree, including `package.json` scripts, `Makefile`s, `.envrc`, `.vscode/tasks.json` and hook managers like husky, so read the diff before you run it.

The copy lives only in the container. Deleting the container deletes any work you haven't pushed, so `bxn rm` looks first. In the workspace's git repository it counts changed or new files, commits on no remote (on any branch, or a detached HEAD), and stashes. If it finds any, it asks before deleting, and when it isn't run from a terminal it refuses. It can't look inside a stopped container, or when the check fails (including a workspace it can't enter): then it asks, and off a terminal it says so and deletes as before. `bxn rm --force` skips the check.

A commit counts as pushed once a remote branch the container knows of has it. A workspace copied from the host keeps the host's remote branches, so a commit made on the host and never pushed counts as unpushed here too.

### Daily Flow with tmux

This is the full flow we use day to day: tmux runs on the host with [Chadmux](https://github.com/chadfennell/chadmux), and each pane shells into a container. Chadmux labels every pane (and its window) `[incus: <name>]` while it is attached to an instance, so you can always tell which container you are typing into. Install it with `./install_shortcuts` (see [Install](#install)).

```bash
tmux new -s project                     # One session per project, on the host

bxn -c project --agent claude         # First time only: claude-project
bxn -c project --agent shell --1pass --gh-token   # shell-project

bxn claude-project                     # Pane 1: the agent container
claude                                  #   ...then start the agent inside it
# prefix + %  (split), then:
bxn shell-project                      # Pane 2: the dev container (tests, git, servers)
# prefix + "  (split), then:
bxn -n shell-project 4000              # Pane 3 on the host: proxy the dev server to localhost:4000
bxn status                             #   ...and check CPU, memory, and disk; space starts/stops, S force-stops
```

Leave tmux with prefix + `d`; containers keep running. Come back with `tmux attach -t project`, and stop everything at the end of the day with `bxn -ka`.

**Chadmux keys.** The prefix is **Ctrl-s**: press it, release, then press the key.

| Keys | Action |
|---|---|
| prefix + `h` / `j` / `k` / `l` | Move to the pane left / below / above / right |
| Ctrl-`h` / `j` / `k` / `l` | Move between panes without the prefix, including across Vim splits ([vim-tmux-navigator](https://github.com/christoomey/vim-tmux-navigator)) |
| prefix + `%` / `"` | Split side by side / top and bottom |
| prefix + `c` | New window |
| prefix + `i` | Back to the last window |
| prefix + `W` | Back to the last session |
| prefix + `M` | Move the current pane to another session (prompts for the target) |
| prefix + `s` | Pick a session from a list |
| prefix + `[` | Copy mode with Vi keys: Space starts a selection, `y` copies to the system clipboard ([tmux-yank](https://github.com/tmux-plugins/tmux-yank)) |
| prefix + `r` | Reload the Chadmux config |
| prefix + `I` | Install TPM plugins (retry if the first install failed) |
| prefix + `d` | Detach, leaving everything running |

The status bar sits at the top ([Dracula](https://draculatheme.com/tmux)) and shows CPU and RAM. Mouse support is off. To update Chadmux, run `git -C ~/.config/tmux pull --ff-only`, then press prefix + `r`.

On macOS, Chadmux's `default-shell` setting points at `/usr/bin/zsh`, which does not exist there. tmux reports the error and keeps your login shell, so everything else still works.

### Templates

Provisioning a container from scratch installs packages, build tools, mise, Oh My Zsh, and whichever plugins you picked. This takes a few minutes. You can skip that on subsequent containers by saving a **template** — a snapshot of a fully provisioned container, stored in the local Incus image store.

**Build once:**

```bash
bxn -c --template my-base
```

This provisions the container (with an empty workspace) and saves it locally as `incus-init/my-base`. Before publishing it removes:

- `GH_TOKEN` and `OP_SERVICE_ACCOUNT_TOKEN` exports from `~/.zshenv`
- the Tailscale node identity and serve certificates (`/var/lib/tailscale`)

Anything else stays in the image, including logins made during the build (for example Claude Code's credentials under `~/.claude`, `gh auth login`, or cloud CLI configs). Log out of those, or remove their files, before saving a template. The original container keeps running with its tokens and tailnet membership intact.

**Reuse instantly:**

```bash
# Spin up a new container from the base image — seconds, not minutes
bxn -c --from my-base my-project

# Same base, different credentials
bxn -c --from my-base --1pass --gh-token my-dev
```

When launching from a template, provisioning (packages, shell setup, Oh My Zsh) is skipped entirely. Only the workspace copy, user creation (if needed), and selected plugins run.

**Manage templates:**

```bash
incus image list             # see saved templates
incus image delete incus-init/my-base  # remove one
```

To rebuild a template under the same name, remove both the container and the
image first (`bxn rm my-base`, then `incus image delete incus-init/my-base`):
`bxn -c --template` refuses a name that either one still uses, before it
builds anything. If the publish fails or is interrupted, the container is
started again with its tokens and Tailscale state back in place.


### Virtual Machines

`bxn -c` provisions a KVM virtual machine (its own kernel) by default. Add
`--container` for a system container instead. Everything else — provisioning,
plugins, user, shell — is identical; only the resources differ. `--vm` is
accepted and says the default out loud.

```bash
bxn -c my-vm                               # VM; copies your cwd into /workspace (incl .git)
bxn -c --no-copy my-vm                     # VM with an empty /workspace
bxn -c --memory 8GiB --vm-cpus 8 my-vm     # override resources
bxn -c --container my-ct                   # a system container
```

**Workspace:** the same as a container: your working tree is copied in
(including `.git`), and `--no-copy` starts empty. Resource
defaults are `20GiB` disk / `4GiB` memory / `4` vCPUs (override with
`--vm-disk`/`--memory`/`--vm-cpus`; the `--vm-*` ones are ignored, with a
warning, for a container). `--memory` works for containers too,
which otherwise share the boxen profile's 6GB limit; a plugin that needs
more raises it, and a figure the host can't back is refused.

**Plugins are VM-aware:** Docker installs natively inside a VM (no
`security.nesting` or syscall interception — those config keys are
container-only and would be rejected by Incus), and Tailscale uses the VM's
native `/dev/net/tun` instead of a device passthrough.

**Templates work the same.** A template has the type it was built with, and
launches from it take that type, because a published image can only launch as
what it is.

```bash
bxn -c --template my-vm-base               # publishes a VM-type template
bxn -c --from my-vm-base my-vm             # launches as a VM
bxn -c --container --template my-ct-base   # publishes a container template
bxn -c --from my-ct-base my-ct             # launches as a container; --container is inferred
```

A flag that contradicts the template's type (`--vm` with a container template,
`--container` with a VM template) fails early with a clear image-type message
rather than a cryptic Incus error. The `--vm-*` resource options apply to a VM
launched from a template too.

> Requires a host that can run VMs (KVM / `/dev/kvm`). On macOS this is the
> Colima VM that `boxen.create` bootstraps. On a host without KVM, pass
> `--container`.


### Tailscale

[Tailscale](https://tailscale.com/) is a private network ("tailnet") between your own devices. Every device that joins gets a stable name and address, and can reach every other device directly, wherever they are. Nothing is exposed to the public internet.

We use it to reach dev servers running inside a container from anywhere on the tailnet: your laptop, your phone, another machine. No port forwarding, no `localhost` juggling, no self-signed certs. Because Tailscale can terminate HTTPS with a real certificate, browser features that need a secure origin (service workers, camera, OAuth callbacks, mobile testing) just work.

There are two ways to set it up. The plugin is the recommended one.

**Option 1: Tailscale inside the container (plugin).** Pick the Tailscale plugin in the TUI or pass `--tailscale`. The container joins the tailnet as its own machine, named after the container:

```bash
bxn -c --tailscale project-dev
```

During creation you're asked for two things:

- **An auth key.** Create one at [login.tailscale.com/admin/settings/keys](https://login.tailscale.com/admin/settings/keys). Use a *tagged* key (for example `tag:incus-dev`) so the container joins as a machine with only the access your ACLs give that tag, not as you with all of your access. Leave it blank to join later by hand.
- **A dev port to serve.** Optional. If you enter `3000`, the plugin runs `tailscale serve` so that `https://project-dev.<tailnet>.ts.net/` goes to port 3000 inside the container. Leave it blank if you'd rather set this up yourself.

The plugin also turns on Tailscale's auto-updates (`tailscale set --auto-update`), so the client in each container keeps itself current.

If you gave an auth key, the plugin prints the machine's HTTPS URL when it finishes. The URL reaches your app once a `tailscale serve` mapping points at it: the dev port you entered, the Supabase preset, or a mapping you add later (see below). Open it from any device on your tailnet and you're looking at the app running in the container. If you join later by hand, `tailscale status` inside the container shows the machine's name.

If you skipped the auth key, join later with:

```bash
bxn shell --with-sudo project-dev "sudo tailscale up --operator=$USER"
```

**Under the [egress allowlist](#egress-allowlist)** (the default for new containers), Tailscale relays through the container's proxy, and `*.tailscale.com` is on its list. The agent isn't Tailscale's operator, so it can't turn on an exit node (a way around the allowlist) or Funnel. Join as root from the host instead (`incus exec shell-project-dev -- tailscale up --hostname=shell-project-dev`, with the container's full name), and change served ports from the host with `bxn serve`:

```bash
bxn serve project-dev            # list the mappings
bxn serve project-dev 443:5173   # tailnet https :443 -> the app on 5173
bxn serve project-dev --off 443  # remove one
```

Give the container's tag no tailnet privileges: no outbound grants, exit nodes or Funnel. Any process in the container can reach whatever devices the tag is allowed to reach, and bxn can't check the policy. Containers with Tailscale aren't confined against a determined agent: with `*.tailscale.com` allowed, a script could start its own Tailscale and join someone else's tailnet. `bxn egress ls` marks them.

To add or change served ports after the fact, run `tailscale serve` inside the container (no sudo needed, since your user is the Tailscale operator):

```bash
# Serve port 5173 on the default HTTPS port (443)
tailscale serve --bg --https=443 http://localhost:5173

# Serve a second app on another HTTPS port
tailscale serve --bg --https=8443 http://localhost:4000

# See what's being served, or reset it
tailscale serve status
tailscale serve reset
```

Since Tailscale runs inside the container, your dev server can bind to `localhost` as usual. The 0.0.0.0 advice below only applies to port proxying.

**Supabase preset.** If your project runs the local Supabase stack, the "Tailscale + Supabase serve" plugin (`--supabase-serve`) applies a ready-made set of mappings so you don't have to type them each time. It pulls in the Tailscale plugin automatically.

| Tailnet HTTPS port | Container port | What it is |
|---|---|---|
| 443 | 3000 | App dev server |
| 4410 | 3010 | Secondary app |
| 4431 | 3001 | Secondary app |
| 5432 | 54321 | Supabase API (Kong) |
| 5433 | 54323 | Supabase Studio |
| 5434 | 54324 | Mailpit / Inbucket |
| 8443 | 8000 | Kong http |

So Supabase Studio is at `https://project-dev.<tailnet>.ts.net:5433/`, and so on.

**Templates.** The Tailscale plugin re-runs when you launch from a template, so each new container joins as its own machine. The template itself holds no node key: `--template` moves `/var/lib/tailscale` (the node key and any `tailscale serve` certificates) out of the container while the image is published, then puts it back. Serve mappings are stored by Tailscale and survive restarts. The Supabase preset re-applies on every launch too, so a template built with it keeps working.

**Option 2: Tailscale on the host.** If the host machine is already on your tailnet and you don't want the container joining separately, proxy the port to the host with `bxn -n` and let the host's Tailscale serve it:

```bash
# Forward host:4000 -> container:4000
bxn -n project-dev 4000:4000

# On the host, terminate TLS with the tailnet cert and proxy to the local port
tailscale serve --bg --https=443 http://127.0.0.1:4000
```

The app is then at `https://<host>.<tailnet>.ts.net/`. In this setup the dev server *must* bind to 0.0.0.0 (see below), since traffic arrives from outside the container. The trade-off is that all containers share the host's single name and set of ports, whereas with the plugin each container gets its own.

**Requirements.** Both options need MagicDNS and HTTPS certificates turned on in the [tailnet admin console](https://login.tailscale.com/admin/dns). Access is tailnet-only and follows your ACLs. VMs (`--vm`) are supported; the plugin uses the VM's own `/dev/net/tun`.

### Expose Container Ports

To access a service running inside a container from your host:

```bash
# Proxy one or more ports to localhost
bxn -n project-dev 4000 3241

# Map different host and container ports
bxn -n project-dev 4000:8080

# Proxy to a specific address (e.g. Tailscale IP)
bxn -n project-dev -b 100.69.177.88 4000

# List active proxies
bxn -n project-dev -l

# Remove a proxy
bxn -n project-dev -r 4000
```

Or use the container/VM IP directly — find it with `incus list` (Linux) or `colima list` (macOS). On macOS, the Colima VM IP (e.g. `192.168.64.6`) is a private address only accessible from your Mac.

To reach the app from other devices over HTTPS, see [Tailscale](#tailscale).

**Important: bind to 0.0.0.0** — most dev servers bind to `localhost` by default, which blocks access from outside the container. You need to bind to all interfaces:

```bash
# Astro
npm run dev -- --host 0.0.0.0

# Next.js
npm run dev -- -H 0.0.0.0

# Rails
bin/rails server -b 0.0.0.0

# Phoenix
mix phx.server  # binds 0.0.0.0 by default, but check config/dev.exs for ip: {127, 0, 0, 1}

# FastAPI
uvicorn main:app --host 0.0.0.0

# Vite (Vue, Svelte, etc.)
npm run dev -- --host 0.0.0.0
```

### Updating Containers

Containers don't have sudo by default (use `bxn shell --with-sudo` for one-off installs), so package updates run from the host via `incus exec`:

```bash
# Update a single container
bxn -u my-project

# Update all boxen managed containers
bxn -ua
```

`bxn -ua` starts stopped containers, updates them, then stops them again. Containers that were already running are left running. Egress containers are updated first and kept up until the rest are done, since an allowlisted container's updates download through its proxy; one that was stopped is stopped again at the end, unless a container that uses it is running by then. Only containers tagged with `user.managed-by=boxen` (set automatically during `bxn -c`) are updated. Non-Debian containers are skipped, and so is a container whose
`bxn -c` is still running. A container whose build never finished (its `bxn -c`
was killed, or failed and you kept the container) is not started: not by
`bxn -ua`, `bxn <name>` or the status view. It may still have the build's
sudo, and under an allowlist its network may not be locked yet. `bxn doctor`
lists these containers; delete them with `bxn rm`.

Logs are written to `~/.local/state/boxen/logs/` and cleaned up on success.

#### Scheduled Updates

Install a daily cron to update all containers automatically:

```bash
bxn cron install         # Daily at 7pm (default)
bxn cron install 3       # Daily at 3am
bxn cron status          # Show current schedule
bxn cron remove          # Remove the cron
```

#### Failure Notifications

If an update fails, or a run stops before it finishes (for example when cron
can't find `incus`), you'll see a notification the next time you open a terminal:

```
⚠️  bxn update failed (2026-04-11 19:00): avex mix-claude
   Run 'ls ~/.local/state/boxen/logs/' to see logs
```

To enable this, add the notification hook to your shell:

```bash
bxn notify-snippet >> ~/.zshrc
```

### Snapshots

Capture environment state for rollback:

```bash
incus snapshot project-dev before-refactor
incus restore project-dev before-refactor
incus info project-dev   # list snapshots
```

### Network Isolation

New containers and VMs join `boxenbr0`, a bridge bxn creates on first use with the `boxen-net` profile and the `boxen-base` rules:

- Instances can't reach each other, services on the host, or private and LAN addresses (including tailnet and cloud metadata ranges). Rejected connections fail at once rather than hanging.
- The internet stays open, and the host can reach every instance: a dev server opens at the instance's IP, and `bxn -n` port forwarding works as before.
- No instance can take another's IP or MAC address.
- The bridge serves no DNS. DHCP hands out public resolvers instead (`1.1.1.1` and `9.9.9.9`; set `BOXEN_RESOLVERS` to change them before the bridge is created).
- IPv6 is off on the bridge.
- bxn assigns each instance its address, recorded on the instance's `eth0`.

It needs Incus 7.5.1 or later with the nftables firewall. On an older Incus, `bxn -c` refuses and explains. `--insecure-network` (or `BOXEN_INSECURE_NETWORK=1`) puts an instance on the default bridge with no isolation instead. The bridge's subnet is a free `10.x.0.0/16`; set `BOXEN_NET_SUBNET` (for example `10.201.0.1/16`) before the first `bxn -c` to choose it.

Instances created before this keep the default bridge. What changes for new ones:

- A container can no longer connect to another container, or to a database or other service running on the host. Run it in the same container, or reach it from the host side.
- Tailscale inside a container can't make direct LAN connections, so it relays (DERP). It's a little slower and still works.

### Egress Allowlist

`bxn egress` limits which internet hosts a container on `boxenbr0` can reach. Its traffic goes through its own proxy ([mitmproxy](https://mitmproxy.org) with bxn's addon, in [`egress/boxen-mitmproxy`](egress/boxen-mitmproxy)) in an egress container (`bxn-egress`), and its network card lets it reach nothing but that proxy. The proxy sees the hostname each connection asks for and, for HTTPS, the server name in its TLS handshake, which must match it. It decrypts nothing, except connections to a host you bind a [placeholder secret](NETWORKING.md#placeholder-secrets) to. [NETWORKING.md](NETWORKING.md) covers what that stops and what it doesn't.

```bash
bxn egress mode my-project enforce      # only listed hosts (restarts it the first time)
bxn egress log my-project               # what it tried to reach, blocked first
bxn egress allow my-project docs.rs     # open connections keep running
bxn egress rm my-project docs.rs        # its open connections through the proxy end
bxn egress baseline my-project off      # only its plugin hosts and its own (on puts the rest back)
bxn egress mode my-project report       # allow all public web traffic, log what enforce would block
bxn egress mode my-project off          # no allowlist
bxn egress ls [my-project]              # modes, proxies, and where each host comes from
bxn egress refresh [my-project|--all]   # finish an interrupted change, review a baseline update, update the proxy
bxn egress upload-limit my-project      # how much it may send a host in an hour before bxn warns
bxn egress upload-limit my-project github.com 5G   # raise one for this container
bxn egress upload-cap my-project on     # under enforce, cut an upload past its limit (off: warn only)
bxn egress log my-project --uploads     # bytes sent to each host, largest first
gh auth token | bxn egress secret set my-project GH_TOKEN github.com api.github.com
                                        # $GH_TOKEN holds a placeholder; its proxy sends the token to those hosts only
bxn egress secret ls my-project         # names and hosts, never values
bxn egress secret rm my-project GH_TOKEN
```

- **Hosts** are hostnames for ports 80 and 443. A leading `*.` matches any subdomain, not the name itself.
- **Secrets** keep a credential out of the container: it holds a placeholder, and its proxy puts the value into requests to the hosts you name, the only ones it decrypts. The container trusts its proxy's certificate authority for them. See [Placeholder secrets](NETWORKING.md#placeholder-secrets) for what that protects and what it doesn't.
- **The list** is the approved baseline (`~/.config/boxen/egress-approved-baseline.txt`, AI APIs, package managers, code hosts and registries; copied from [`egress/baseline.txt`](egress/baseline.txt) on first use), your additions for every container (`bxn egress allow --all`, kept in `~/.config/boxen/egress-baseline.txt`), and the container's own hosts. When an update changes the shipped baseline, nothing uses it until `bxn egress refresh` shows you the difference and you approve it.
- **A narrower list** for sensitive work: `bxn egress rm <container> <host>` takes a host off that container's list even when it comes from the baseline, your additions or a plugin, and `bxn egress allow` puts it back. It removes that exact entry, so a name a remaining wildcard still matches stays reachable; bxn warns and names the wildcard to remove instead. `bxn egress baseline <container> off` leaves out the baseline and your additions, so the container keeps only its plugin hosts and its own. A build needs the baseline, so turn it off once `bxn -c` has finished. `bxn egress ls <container>` shows both, and the hosts removed for it.
- **New containers** (`bxn -c`) are built on the allowlist (`--egress enforce`; `--egress off` for none). Plugins that take no credentials install first, with the internet open; then the container is locked, and only then do the workspace and the plugins that take credentials go in. A container from a template is locked before its first start, since a template may hold logins or startup services.
- **Turning it on** for an open container stops it, locks its card, ends its old proxies, moves it to a fresh address so no old connection survives, and starts it again. Until that finishes it won't start on its own, and `bxn` won't start it; `bxn egress refresh` finishes an interrupted one.
- **Proxy settings** (`HTTP_PROXY`, `HTTPS_PROXY`, a narrow `NO_PROXY` that also covers Docker's networks, `npm_config_proxy`/`npm_config_https_proxy` for npm, pnpm, yarn and the install scripts they run, `NODE_USE_ENV_PROXY=1`, `ELECTRON_GET_USE_PROXY=1`) go into the Incus environment, `/etc/environment`, every systemd service, and apt. Tools that keep proxy settings in their own files get them from their plugin (`plugin_proxy`; Docker's client config, so builds and containers inside Docker use the proxy). Under `enforce`, a tool that ignores all of these fails with a DNS error rather than getting around the proxy; the note in the agents' instructions says how to point such a tool at the proxy. Node's built-in `fetch` needs Node 22.21 or 24 or later for this.
- **Without DNS**: an allowlisted container can't look names up itself; the proxy does it.
- **In the status view** (`bxn`), allowlisted containers show 🔒 (enforce) or 🔓 (report), and their details have **Network** and **Rules** tabs (h/l). Network lists what the container tried to reach, blocked first: `a` allows the selected host for that container, `A` for every container, each after a y/n naming the exact host and scope. `b` blocks it for that container only, wherever its entry comes from, as `bxn egress rm` does; for a host a wildcard also lets through, it names every entry to remove instead. Rules lists its hosts and where each comes from; `d` removes one of the container's own. `m` changes the mode. A row shows "allowing…", "blocking…" or "removing…" while its change runs, and both tabs update as soon as it finishes. A host logged as blocked that is now listed reads "allowed now", and one logged as allowed that has been removed reads "blocked now" ("unlisted now" under report).
- **Tunnels used for another name** (a connection opened for an allowed host whose TLS handshake names a different one) are closed under `enforce` and let through under `report`, and logged either way. `bxn egress log` lists them first, under WARNINGS; `bxn egress ls` and the Network tab flag them too. See [Tunnels used for another name](NETWORKING.md#tunnels-used-for-another-name).
- **Large uploads** to one host (by default over 250M in an hour, or 2G for agents' APIs, code hosts and registries) are logged; the names under one wildcard share a count (a name with its own limit keeps its own), so spreading an upload over them doesn't multiply the limit. `bxn egress log` lists them under WARNINGS, with how to raise that host's limit; `bxn egress ls` and the Network tab flag them too. With `bxn egress upload-cap <container> on` under `enforce`, the upload is cut instead. Limits come from [`egress/upload-limits.txt`](egress/upload-limits.txt), then `~/.config/boxen/egress-upload-limits.txt`, then the container's own. This is an alarm for bulk uploads, such as a whole repository, not a guard against leaks: a small secret passes. See [Upload warnings](NETWORKING.md#upload-warnings).
- **Proxy updates**: when an update to bxn changes the proxy, `bxn egress refresh --all` rebuilds it in each egress container and moves every container to it, keeping open connections. `bxn egress ls` and `bxn doctor` say when one is out of date.
- **Separate egress containers** (`--egress-container <name>` on `bxn egress mode`, making `bxn-egress-<name>`) keep groups of containers, such as different clients' work, from reaching each other's proxies. Each egress container is one security boundary.
- **The old name**: egress containers used to be called `boxen-egress`. A container made then keeps using that one, and `bxn egress` manages it as before; new containers use `bxn-egress`, so a host can have both until the older containers are gone.

What an allowlist doesn't stop: data sent to an allowed host (a gist, a package upload), and some of what is reachable through an allowed shared front end such as a CDN. Hosts in the baseline that accept uploads from anyone with an account are marked `upload:` in the file. [NETWORKING.md](NETWORKING.md#what-remains) has the details.

## When a Create Fails: bxn doctor

`bxn doctor` checks what would stop bxn creating or starting containers, and prints the fix for each problem it finds. It changes nothing, and exits 1 when something would block a create or start. It checks:

- **Incus**: the server answers, and has the version, nftables firewall and per-container network rules that isolation needs.
- **The lock** bxn commands share: one with no owner, or whose process ID now belongs to something else (after a reboot, say), makes every command wait 15 minutes and fail.
- **boxenbr0**: a /16 that no route or other network overlaps (a VPN often does), the host's interface, IPv4 forwarding, the DHCP server, ufw rules, two containers on one address, and containers a failed create left unlabelled.
- **Egress**: each egress container is running, starts at boot, answers and runs the current proxy build; each allowlisted container has a listening proxy and no unfinished lockdown; proxies and network rule sets left for containers that are gone.
- **Plugins**: the configured [plugin source](#plugins-from-a-repository), if any, is a directory or a fetched repository with plugins in it; one not fetched yet is a warning, since the first create has to reach it.

The host checks (interface, forwarding, DHCP) run only when the Incus server is on the same machine. Checks that need root, such as the firewall rules themselves, aren't in it yet.

## Runtime Management

Containers come with [mise](https://mise.jdx.dev/) pre-installed. Install runtimes per-project:

```bash
cd /workspace
mise use python@3.12 node@20
```

Or add a `mise.toml` to your project — `boxen.create` runs `mise install` automatically if one exists.

## Linux Gotchas

### Firewall (UFW)

For `boxenbr0`, bxn adds what it needs when it creates the bridge (it asks for sudo): DHCP in on the bridge, and forwarding out of it. It opens no DNS, because the bridge serves none.

For the default bridge (`--insecure-network` and older instances): if UFW is enabled on the host, its default DROP policy will block traffic on the Incus bridge. See the [Incus firewall documentation](https://linuxcontainers.org/incus/docs/main/howto/network_bridge_firewalld/#ufw-add-rules-for-the-bridge) for setup instructions. The things you'll need to allow:

- **DHCP + DNS** — containers need these to get an IP address and resolve names
- **Outbound forwarding** — containers need a route through the host to reach the internet. Optionally, if you use `--proxy`, the proxy port on the host must also accept connections from the bridge

### IPv6

If your host doesn't have IPv6 internet, [disable it on the bridge](https://linuxcontainers.org/incus/docs/main/reference/network_bridge/):

```bash
incus network set incusbr0 ipv6.address none
```

Without this, containers get an IPv6 address from Incus and prefer it (per RFC 6724). The symptom is confusing: `ping` works (resolves to IPv4) but `apt-get update` hangs trying to reach mirrors over IPv6.

## Tests

Each `tests/*_test.sh` runs on its own with Bash and exits 0 when it passes. To run them all and exit nonzero if any fails: `rc=0; for t in tests/*_test.sh; do bash "$t" || { echo "FAILED: $t"; rc=1; }; done; [ "$rc" = 0 ]`. They use fakes (`tests/lib/fake_incus`, `tests/lib/fake_systemd`), so they need no Incus. The scripts under `tests/host/` need real Incus or systemd; each says where to run it.

`tests/egress_proxy_test.sh` runs the egress proxy's own tests (`egress/boxen-mitmproxy/test_*.py`), including the proxy end to end on loopback. They need the mitmproxy that `egress/mitmproxy-requirements.txt` pins: the script uses `BOXEN_MITMPROXY_PYTHON`, or `python3` if it has it, or builds a virtual environment from the requirements in `~/.cache/boxen` (Python 3.12 or 3.13, and the network the first time). Without any of them it skips.

### Property tests

`tests/property_test.sh` runs stateful property tests with [Hypothesis](https://hypothesis.readthedocs.io/): it drives the real `egress/boxen-egress-ctl` on the fake systemd through random sequences of commands, faults (a failed check, a generation that won't start, the ctl killed partway), reboots and two commands at once, and checks the state machine's invariants after every step. `tests/property/test_egress_ctl.py` lists them. Without Hypothesis it skips (`python3 -m pip install --user hypothesis`).

```bash
bash tests/property_test.sh                                   # 50 fixed sequences, about two minutes
BOXEN_PROPERTY_SEED=random BOXEN_PROPERTY_EXAMPLES=1000 \
  BOXEN_PROPERTY_STATS=1 bash tests/property_test.sh          # explore; failures are kept in .hypothesis/
```

A failure prints the shortest sequence of commands it could find that breaks an invariant (unless `BOXEN_PROPERTY_SHRINK=0`, which reports it as found). Turn it into an example in `tests/egress_ctl_state_test.sh` when it's a real bug.
