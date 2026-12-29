# GitHub Copilot for Hermes Agent

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) model-provider plugin that lets
Hermes use your GitHub Copilot subscription. It runs the
[GitHub Copilot OpenAI bridge](https://github.com/paq85/github-copilot-openai-bridge) for you:
the plugin downloads a pinned bridge release, installs it and starts it in the background, so there
is nothing to clone, build or run by hand.

The repository also includes an optional [native image-generation companion](image-gen-companion/).
It requires an image-capable upstream bridge release; the bridge pinned here does not yet support it.
Each profile must explicitly approve its image endpoint; cloning or importing the profile does not copy approval.
The companion cannot verify which profile or Copilot account owns the listener. Chat setup is unchanged.

## Requirements

- Node.js 20.19+ on the 20.x line, or Node.js 22.12+ (Node.js 21 is not supported; tested on 24 and 26)
- GitHub Copilot access, signed in via the Copilot CLI on this machine

## Install

```bash
hermes plugins install paq85/hermes-plugin-github-copilot --enable
```

That is the whole setup. Then pick the provider like any other, e.g.
`hermes --provider copilot-bridge -m auto` (or `hermes model` / `/model`, where it is listed as
**GitHub Copilot (bridge)**). The install asks no questions and needs no API key or other config:
the plugin supplies the placeholder key Hermes requires.

Plugins are **per Hermes profile**: install and enable the plugin in each profile that should use it.

```bash
# A specific profile
hermes -p <profile> plugins install paq85/hermes-plugin-github-copilot --enable

# From a local checkout (on Windows use two slashes after file:, e.g. file://C:/...)
hermes -p <profile> plugins install "file://C:/path/to/hermes-plugin-github-copilot" --enable
```

`--enable` switches the plugin on right away; without it, run `hermes plugins enable copilot-bridge`.
Or in `config.yaml`:

```yaml
model:
  provider: copilot-bridge
  model: auto            # any id from the model picker
```

## How it works

- **Download and install.** This plugin version pins bridge release **v2.0.0**
  (`BRIDGE_VERSION` in `bridge_process.py`). As soon as Hermes loads the plugin (right after
  `plugins install --enable`, the running gateway reloads it), the plugin downloads that release
  from GitHub, runs `npm ci` and keeps it in a per-user directory:
  `%LOCALAPPDATA%\hermes-plugin-github-copilot\bridge\v2.0.0` on Windows,
  `~/.cache/hermes-plugin-github-copilot/bridge/v2.0.0` elsewhere. It is shared by every Hermes
  profile and process; when a plugin update pins a newer bridge, the old version is removed once
  nothing runs from it. If that first install hasn't finished (or failed), the first message does it.
  Bridge v2 uses the [Microsoft Copilot SDK](https://github.com/microsoft/copilot-sdk)
  (`@microsoft/copilot-sdk`), whose npm package ships the native runtime for Windows, macOS and
  Linux (x64 and arm64); the launcher also still recognizes older `@github/copilot-sdk` builds.
- **Start on demand.** When you use the provider, the plugin starts the bridge on `127.0.0.1:8788`
  and points Hermes at it. One bridge serves every Hermes process on that port and exits by
  itself after `COPILOT_BRIDGE_IDLE_MINUTES` without requests. Chat checks whether the listener
  accepts the configured bearer; this check does not establish process, profile or account ownership.
- **Hermes owns context compaction.** Bridge v1.5.0 and later turn off Copilot's own session compaction, so
  Hermes alone decides when and how to compact (its `compression` settings). If a prompt no
  longer fits (for example Fusion routed a turn to a model with a smaller window), the bridge
  answers with a context-length error and Hermes compacts and retries.
- **One Copilot session per Hermes conversation.** Every request carries the Hermes session id
  (`session_key`), so the bridge continues that conversation's own Copilot session and explains
  when it can't. A gateway restart keeps a bridge that already runs the pinned version, so live
  sessions and the prompt cache survive it (an older bridge is still replaced).
- **Local only, no windows.** The bridge listens on `127.0.0.1` only. On Windows, `npm ci` and
  the bridge start without a console window, so nothing pops up, even when Hermes has no console.
- **Packaged Hermes on Windows.** The Hermes desktop app puts its own bundled tools (node, npm,
  gh) first on its PATH, and those can't be started from a plugin ("Access is denied"). The plugin
  uses your own Node.js install and keeps Hermes' tool directories off the bridge's PATH, so the
  Copilot CLI doesn't pick up Hermes' bundled `gh` and report itself signed out.
- **Logs.** Download, `npm ci` and bridge output go to `$HERMES_HOME/logs/copilot-bridge.log`
  (requests, cache hits, cost, context fill).

| Env var | Default | Purpose |
| ------- | ------- | ------- |
| `COPILOT_BRIDGE_PORT` | `8788` | Port of the plugin-started bridge |
| `COPILOT_BRIDGE_BASE_URL` | unset | Use a bridge you run yourself; the plugin then never downloads or starts one |
| `COPILOT_BRIDGE_API_KEY` | `copilot-bridge` | Optional. Key Hermes sends and the plugin-started bridge requires |
| `COPILOT_BRIDGE_IDLE_MINUTES` | `30` | Bridge exits after this many idle minutes (`0` = never) |
| `COPILOT_BRIDGE_STOP_ON_EXIT` | unset | Stop the bridge when the Hermes process that started it exits |
| `COPILOT_BRIDGE_RUNTIME_DIR` | per-user cache | Where downloaded bridge versions are installed |
| `COPILOT_BRIDGE_SOURCE` | unset | Development: install from a local bridge checkout instead of downloading the pinned release |
| `COPILOT_BRIDGE_USAGE_FILE` | `logs/copilot-bridge-usage.jsonl` under the shared Hermes data root | Override for both bridge and dashboard. Relative paths are based on that root; prefer absolute paths for self-managed bridges. |

What the bridge offers (model catalog, context sizes, Fusion, reasoning, vision, session
continuation, cost reporting) is documented in the
[bridge README](https://github.com/paq85/github-copilot-openai-bridge#readme).

## Choosing a model: auto or a specific model, not a Fusion tier

Fusion tiers (`fusion`, `fusion-high`, `fusion-max`) route **each request** to a different
model, and Copilot enforces that model's context window per request. Hermes learns one context
window when a chat starts and keeps it for the whole session, so it cannot follow that. The
bridge therefore advertises one conservative window (200k) for `auto` and every Fusion tier (see
[the bridge README](https://github.com/paq85/github-copilot-openai-bridge#context-windows-of-auto-and-fusion)).

Why Hermes can't track Fusion dynamically:

- Hermes fixes the window per chat at start. Nothing in the request tells it which model Fusion
  picked before the answer arrives.
- The only runtime adjustment is overflow recovery (`agent/turn_overflow.py`,
  `_adopt_provider_context_limit`): when the provider's error reports a limit, Hermes adopts it
  and saves it permanently (`save_provider_context_length`).
- Advertising 272k therefore only helps until the first Claude turn overflows; after that Hermes
  is pinned to 200k again.
- Hermes plugins get no agent or compressor handle, so a plugin cannot change the window per
  request.

**Recommendation:**

- **`auto`** - a safe general default: one conservative 200k window for the whole chat.
- **A specific model** (`claude-sonnet-5.5`, `gpt-6.1-sol`, ...) - best predictability: the
  catalog window matches the model that answers.
- **Context size: the "Large context" switch.** Hermes' model picker shows a Large context
  switch on any model whose provider also lists `<model>-900k`. Models with a size choice
  (e.g. `claude-haiku-5.5`) and Fusion Standard are listed that way: off is the default
  (smaller) tier, on is the long tier with its real window (e.g. 872k for Haiku, 900k for
  Fusion). Fusion High has no long tier: Copilot rejects prompts over 200k there. Older IDs
  (`fusion-1m`, `fusion-200k`, `<model>-1m`, `<model>-100k`) still work but are not listed.
- **Fusion tiers** - still route per request, so for long chats turn on Large context or pick
  a specific model.

## Cost

The bridge reports the AI units (AIU) Copilot billed for each request, and the plugin hands
Hermes the billed price: 1 AIU = US$0.01. Hermes stores it per turn as an **actual** cost,
even though Copilot is a subscription. A response without AI units (an older bridge) is left
unpriced.

## Model prices

The bridge lists Copilot's per-model token prices (AIU per million tokens, 1 AIU = US$0.01) and
the plugin passes them to Hermes' model picker, so the desktop's **Model pricing** setting shows
$/Mtok for each model. `-900k` entries show the long tier's prices; `auto` and Fusion route per
request and have no price. Hermes has no plugin hook for picker prices, so the plugin adds
itself to Hermes' price table (`hermes_cli.models_pricing`); a Hermes without that table shows
no prices. The picker fills prices in the background: open it twice, or press Refresh models.

## Usage dashboard

The plugin-managed bridge appends request metadata to `logs/copilot-bridge-usage.jsonl`
under the shared Hermes data root. A named profile (`<root>/profiles/<name>`) uses the same
file as the root, whether Hermes Desktop was installed by script or from the Microsoft Store.
Without `HERMES_HOME`, the native defaults are `%LOCALAPPDATA%/hermes` on Windows and
`~/.hermes` on macOS and Linux (including any `HERMES_DATA_DIR_SUFFIX`).

The dashboard shows shared bridge totals, plus any legacy usage log in the active profile.
No log files are moved or rewritten. A bridge already running at upgrade time keeps writing to
its original file until it exits; the next launch uses the shared path. Set
`COPILOT_BRIDGE_USAGE_FILE` in both environments if you manage the bridge yourself and want
the dashboard to read its file. For separate Hermes roots running concurrently, use distinct
bridge ports to avoid reusing one root's bridge from another root.

The usage logs never store prompts, responses or tool contents. The dashboard shows costs,
token/cache usage, latency, errors, session continuity and active bridge sessions.
The Copilot cost chip also shows **Last used** for the focused chat (including its earlier
segments after context compression): the latest
backend model reported by Copilot for that chat, not a prediction of which model
Fusion or Auto will pick next. Hover to see the route used for that request and
when it completed. The label refreshes within about five seconds while the chip
is visible and is omitted when there's no matching usage record.
Open **Copilot** from the Hermes Desktop sidebar or the command palette. If the desktop half is
not enabled yet, enable **Copilot Bridge** in **Capabilities > Plugins**. Data starts after bridge
v1.7.0 is running and a request is made.

## Troubleshooting

- **`Unknown provider 'copilot-bridge'`**: the plugin isn't installed and enabled in the profile you launched. Plugins don't carry across profiles; check with `hermes -p <profile> plugins list`.
- **GitHub Copilot (bridge) missing from the model picker** (desktop Settings, chat composer, `/model`): the pickers list only providers with a credential, and the desktop ones only credentials you added explicitly. The plugin adds its own key to the profile's credential pool as such an entry (`manual:copilot-bridge-plugin` in `hermes auth list`), since installing and enabling it is that explicit choice. Plugins before 1.0.2 didn't, so update the plugin (`hermes -p <profile> plugins update copilot-bridge`) and then run `hermes gateway restart`: the running gateway keeps the provider it loaded first, and closing the desktop app doesn't stop it. If you remove that credential with `hermes auth remove`, the plugin leaves it removed.
- **The bridge doesn't start**: check `copilot-bridge.log` in your Hermes home (`$HERMES_HOME/logs/`), which holds the download and `npm ci` output, and confirm `node --version` reports 20.19+ (20.x) or 22.12+. The first start needs access to `github.com` (download) and the npm registry.
- **`port 8788 is used by another server`**: something else listens on the port; set `COPILOT_BRIDGE_PORT` to a free port.
- **Bridge answers 500 with `Not authenticated`**: sign in with the Copilot CLI (`copilot` then `/login`) in a normal terminal, then try again.
- **Coming from the `copilot-proxy` plugin** (`paq85/copilot-openai-proxy`): this plugin replaces it under new names: provider `copilot-bridge` (was `copilot-proxy`) and `COPILOT_BRIDGE_*` settings (were `COPILOT_PROXY_*`), with no aliases. Install this plugin, change `model.provider: copilot-proxy` to `copilot-bridge` in your config, and remove the old plugin (the uninstall skill below removes its leftovers too).

## Uninstalling

Agents can do all of this for you: the repo ships a skill, [`skills/copilot-bridge-uninstall`](skills/copilot-bridge-uninstall/SKILL.md), whose script (`python skills/copilot-bridge-uninstall/scripts/uninstall_copilot_bridge.py`, dry run by default, `--apply` to delete) covers every item below across all profiles, and the legacy `copilot-proxy` plugin too. Copy the folder into a Hermes `skills/` directory to make it available as a skill.

`hermes plugins remove copilot-bridge` (or the desktop Plugins page) only deletes the plugin directory of **the profile you ran it in**. Hermes has no uninstall hook for model-provider plugins, so the plugin cannot clean up after itself. If "GitHub Copilot (bridge)" is still in the model picker afterwards, check these:

- **Another profile still has the plugin.** Plugins are per profile; run `hermes -p <profile> plugins list` for each one, and remove it everywhere (`plugins.enabled` in that profile's `config.yaml` should no longer list `copilot-bridge`).
- **The running Hermes process still has the provider registered.** Hermes discovers provider plugins by adding new ones and never un-registers a removed one, so the entry stays until you **restart the gateway** (`hermes gateway restart`; closing the desktop app leaves it running) and reopen the desktop app.
- **Gateway restarts replace the bridge.** The bridge is detached and shared, so it would outlive a gateway restart. When the plugin loads inside a Hermes gateway (`_HERMES_GATEWAY=1`), it stops the bridge already listening on the port (only one that accepts the plugin's key, and never a bridge you run yourself via `COPILOT_BRIDGE_BASE_URL`); the next use starts the pinned version. This happens once per gateway process.
- **The bridge process** exits by itself when idle; to stop it immediately, end the `node` process listening on port 8788. The downloaded bridge (`%LOCALAPPDATA%\hermes-plugin-github-copilot\`) and the bridge log and usage JSONL can be deleted.

## Development

```bash
python -m unittest test_plugin -v                       # on Windows: py -3 test_plugin.py -v
COPILOT_BRIDGE_SOURCE=../github-copilot-openai-bridge python -m unittest test_plugin -v
```

The tests that start the bridge need Node.js, a signed-in Copilot CLI and access to GitHub (they
download the pinned release); with `COPILOT_BRIDGE_SOURCE` set, one of them installs from that
local bridge checkout instead. The [companion tests](image-gen-companion/#offline-integration-tests)
exercise Hermes' native `image_generate` against an authenticated loopback fixture without Copilot
credentials. `AGENTS.md` has the versioning and release rules.

## Files

- `plugin.yaml`, `__init__.py` — the Hermes plugin (provider `copilot-bridge`)
- `bridge_process.py` — downloads, installs, starts and stops the bridge (no Hermes imports)
- `dashboard/` — usage dashboard backend API
- `desktop/` — Hermes Desktop usage dashboard
- `image-gen-companion/` — optional native image-generation backend and its offline tests
- `test_plugin.py` — tests
- `skills/copilot-bridge-uninstall/` — agent skill that removes the plugin from every profile
- `AGENTS.md` — guidance for coding agents
