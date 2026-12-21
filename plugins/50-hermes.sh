PLUGIN_ID="hermes"
PLUGIN_NAME="Hermes Agent"
PLUGIN_DESC="Nous Research's agent, for any model provider"
PLUGIN_DEFAULT=0
PLUGIN_CLI_FLAGS="--hermes"
PLUGIN_AGENT_COMMAND="hermes"
# What Hermes reaches at Nous Research:
#   hermes-agent.nousresearch.com   its documentation;
#   hermes-assets.nousresearch.com  the mirror `hermes update` and `hermes pm`
#                                   fall back to for pinned downloads;
#   portal.nousresearch.com         Nous Portal's sign-in;
#   inference-api.nousresearch.com  Nous Portal's models.
# upload: the last two take data from any Nous account. The rest of an install
# comes from hosts the baseline allows (GitHub, PyPI, nodejs.org). Hermes
# works with many other providers; OpenAI's and Anthropic's hosts are in the
# baseline, and any other (OpenRouter, say) needs a `bxn egress allow`.
PLUGIN_EGRESS_ALLOW="hermes-agent.nousresearch.com hermes-assets.nousresearch.com portal.nousresearch.com inference-api.nousresearch.com"
# The installer's setup wizard needs a terminal, so the build skips it: this
# picks the provider and model, and signs in.
PLUGIN_LOGIN_COMMAND="hermes setup"

# Installed means it starts: an install that failed partway can leave the
# command behind, and one that doesn't run should be installed again.
plugin_is_installed() {
  incus exec "$CONTAINER_NAME" -- su - "$HOST_USER" -c \
    'test -x "$HOME/.local/bin/hermes" && "$HOME/.local/bin/hermes" --version' &>/dev/null
}

plugin_install() {
  log "Installing Hermes Agent..."
  # Provision system dependencies as root through the host, so the user never
  # needs sudo. Hermes's own Node links libatomic.so.1, which the installer
  # would otherwise try to install with sudo.
  incus exec "$CONTAINER_NAME" -- bash -s <<'DEPS' || return 1
    set -euo pipefail
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y libatomic1
DEPS
  # The installer clones Hermes into ~/.hermes/hermes-agent, brings its own uv,
  # Python and Node, and links ~/.local/bin/hermes. It's fetched from the
  # repository rather than hermes-agent.nousresearch.com/install.sh, so a
  # build needs no host beyond the baseline's. Left out, both remembered by
  # `hermes update`:
  #   the browser (Chromium), a large download most boxes don't use:
  #   `hermes pm install chromium` adds it later;
  #   the computer-use driver, which has no desktop to drive in a box.
  incus exec "$CONTAINER_NAME" -- su - "$HOST_USER" -c 'bash -s' <<'HERMES'
    set -euo pipefail
    # Downloaded whole before it runs, so a download cut short runs nothing.
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    curl -fsSL -o "$tmp/install.sh" https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh
    bash "$tmp/install.sh" --non-interactive --skip-browser --skip-computer-use
    # The installer can end well without the command: check it starts.
    "$HOME/.local/bin/hermes" --version >/dev/null
HERMES
}
