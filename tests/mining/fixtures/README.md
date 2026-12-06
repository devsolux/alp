# Mining test fixtures

`gateway_metrics_sample.txt` is the expected Pearl gateway Prometheus shape.
On an H100, Pearl's Docker miner exposes vLLM metrics on `:8000/metrics`, while
the gateway listens on `/tmp/pearlgw.sock` and does not expose `:8339/metrics`.
Keep this fixture as the target contract if Pearl adds gateway metrics. Re-capture
by:

1. On an H100 host, run `alp mine init --provider vllm-pearl`, then
   `alp mine start`, which launches the Pearl Docker image.
2. `curl http://127.0.0.1:8339/metrics > gateway_metrics_sample.txt` once
   the gateway exposes metrics and at least 10 shares have been submitted.
3. Strip any cardinality bombs (per-prompt or per-block-time histograms)
   that bloat the file.
4. Commit, citing the Pearl commit/tag the capture was taken against.

If Pearl renames metrics, update `mining/_metrics.py::PROM_*` constants and
re-capture.
