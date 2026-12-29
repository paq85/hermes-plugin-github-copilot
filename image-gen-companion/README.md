# Copilot image generation for Hermes

This optional backend routes Hermes' built-in `image_generate` tool to `POST /v1/images/generations` on the local GitHub Copilot bridge. It does not replace the chat provider, and installing the chat provider does not enable it. It sends `{"prompt": "…"}` as UTF-8 JSON and saves the returned PNG in the active profile's `cache/generated/images/` for Hermes' attachment flow. The result does not echo the prompt.

## Release dependency

The model plugin's current bridge pin, **v2.0.0**, does not implement the image endpoint. This change leaves that pin alone. Image generation depends on an upstream [bridge release](https://github.com/paq85/github-copilot-openai-bridge/releases) that adds `POST /v1/images/generations` (expected to be a MINOR release; the tag does not yet exist). Before shipping image support with the managed bridge, update the pin to the published tag and verify the released pair. The companion can also use a trusted, explicitly configured local bridge that already implements the endpoint. HTTP 404 means you should check bridge compatibility before sending another prompt.

## Requirements and activation

- Hermes with the native `ImageGenProvider` plugin API and Pillow.
- The `copilot-bridge` model plugin **2.2.0 or later** in the same profile, with its `ensure_image_bridge` hook and existing bearer resolver. No separate image API key is needed.
- The profile's own Hermes process, not a process routing a turn into another profile. The model provider must already have been loaded by normal Hermes initialization. Neither availability checks nor image dispatch trigger model-provider discovery: a scan can start a background bridge install or run the chat gateway's restart probe before image approval can be checked. Normal chat initialization and its own listener checks are unchanged. The registered API URL must use literal `127.0.0.1` or `::1` and end in `/v1`. Image bootstrap and generation bypass proxy settings and do not follow redirects.
- Explicit approval from the operator for this profile and the exact registered URL (without a trailing slash). Enabling the companion, setting `COPILOT_BRIDGE_BASE_URL`, using a distinct port/key, or carrying over the earlier `image_gen.copilot_bridge_trusted_endpoint` setting does not grant approval. Without approval the image path does not resolve the bearer, probe or start the bridge, or send the prompt. Chat is unchanged.

**This is consent to use a potentially shared listener, not profile or account isolation.** Two Hermes processes can use the same managed port and default bearer. Images use the Copilot authentication available to the process running the bridge, not necessarily the Hermes profile that sends the request. `/v1/sessions` returning 200 does not identify the listener, its Hermes profile or its Copilot account. Once you opt in, the probe sends the bearer to whoever is listening at that URL, and a listener that answers 200 can receive the prompt. Only opt in if you trust whoever controls that endpoint and accept any sharing. If profiles need different accounts, provision separate bridges with distinct loopback endpoints, separate Copilot credentials and a distinct bearer for each bridge. The companion cannot verify that setup; don't opt in if you can't establish it independently. Chat retains its existing shared defaults.

Once an image-capable bridge is available, copy `plugin.yaml`, `__init__.py` and `consent.py` from this directory into the target profile's `plugins/copilot-bridge-image/` directory. Run the Hermes commands against that same profile (add `-p <profile>` for a named profile). In the approval command, replace `/absolute/hermes/profile/home` with the actual Hermes home for that profile: for example, `~/.hermes` for the default profile on a standard Unix install, or `~/.hermes/profiles/<profile>` for a named one. Substitute your actual trusted URL. This example explicitly approves the default, possibly shared endpoint:

```sh
hermes plugins enable copilot-bridge-image
python "/absolute/hermes/profile/home/plugins/copilot-bridge-image/consent.py" approve "/absolute/hermes/profile/home" http://127.0.0.1:8788/v1
hermes config set image_gen.provider copilot-bridge-image
hermes config set image_gen.model copilot-native
```

The offline approval command uses only local files; it neither contacts nor authenticates the listener. It records the exact URL, resolved Hermes home path and filesystem directory identity in `.copilot-bridge-image-approval.tmp` at the profile root. Hermes clone and export omit that file, and a copied receipt is not accepted in a different directory. Clone or import, rename or move, or a change to the URL requires approval in the resulting profile. To revoke approval for future requests, delete that file; this does not cancel requests already in flight.

This filesystem binding prevents accidental reuse, not deliberate tampering by someone who can write the local profile. It is not cryptographic proof of profile ownership. A symlink alias resolving to the same directory is the same profile for this check, and restoring files into the original directory or reusing its filesystem identity can retain approval if the receipt is also restored. Treat the receipt as local state, not backup or distribution content.

`copilot-native` is a Hermes label, not a model sent to Copilot. Ensure the `image_gen` toolset is enabled on the target surface, and use a process that has loaded the plugin. To remove the companion, first revoke approval, then restore the previous `image_gen` settings and run `hermes plugins remove copilot-bridge-image` in each profile where you installed it. Generated files already in the profile's image cache are not removed.

## Behavior

Text-to-image only: no editing, reference images, upscaling or explicit image dimensions. The bridge chooses the dimensions; put composition guidance in the prompt. The companion accepts exactly one fully decodable PNG, with limits of 32 MiB for the JSON body, 20 MiB for PNG bytes and 16 million pixels. Each generation sends one POST and may spend Copilot credits depending on account eligibility and quota. The companion does not automatically retry or fall back.

The image POST uses a 610-second socket timeout (the bridge contract allows up to 600 seconds for generation, with time left for its reply). This is not a wall-clock deadline. A local `bridge_timeout` and an HTTP 504 from the bridge are distinct; neither means no credits were spent. Check before retrying.

## Offline integration tests

From this directory, using Hermes' Python environment:

```sh
PYTHONPATH=/path/to/hermes \
COPILOT_MODEL_PLUGIN_SOURCE=/path/to/hermes-plugin-github-copilot \
/path/to/hermes/python -m unittest discover -s tests -v
```

These tests copy both plugins into disposable Hermes homes, run real plugin discovery and `image_generate` dispatch, and verify exact cached bytes and gateway attachment-tag extraction against a loopback fixture. Separate Hermes processes test independently created profiles, real Hermes config and full clones, and an export/import back to the original path against a listener accepting the shared default bearer. A filesystem copy test also checks the directory binding even if the approval file is copied. The refusal cases check that no bearer is resolved and neither the probe nor the image POST reaches the listener. The tests make no Copilot requests and do not establish that the released bridge pair, a real Copilot account or live attachment delivery works.