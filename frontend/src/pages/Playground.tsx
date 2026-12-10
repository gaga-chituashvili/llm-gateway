import { FormEvent, useMemo, useRef, useState } from "react";
import {
  api,
  ApiError,
  errorFromResponse,
  formatCost,
  RequestLog,
  storage,
  vendorOf,
} from "../api";
import { readSSE } from "../sse";
import { Empty, ErrorBox, Loading, StatusBadge } from "../components/States";
import { useAsync } from "../useAsync";

interface RunInfo {
  requestId: string | null;
  deployment: string | null;
  upstreamModel: string | null;
  clientLatencyMs: number;
  attempts: RequestLog[] | null;
  attemptsError: unknown;
}

async function fetchAttempts(requestId: string): Promise<RequestLog[]> {
  // a streamed request is written to the database right after the last chunk,
  // so the first lookup can come a moment too early
  for (let i = 0; i < 5; i++) {
    try {
      return (await api.request(requestId)).attempts;
    } catch (e) {
      if (!(e instanceof ApiError && e.status === 404) || i === 4) throw e;
      await new Promise((r) => setTimeout(r, 300));
    }
  }
  return [];
}

export default function PlaygroundPage() {
  const models = useAsync(() => api.deployments(), []);
  const aliases = useMemo(
    () => Array.from(new Set((models.data?.data ?? []).map((d) => d.alias))),
    [models.data],
  );

  const [apiKey, setApiKey] = useState(storage.playgroundKey());
  const [model, setModel] = useState("");
  const [system, setSystem] = useState(
    "You are a helpful assistant. Keep answers short.",
  );
  const [user, setUser] = useState("");
  const [stream, setStream] = useState(true);

  const [output, setOutput] = useState("");
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [stopped, setStopped] = useState(false);
  const [info, setInfo] = useState<RunInfo | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const selectedModel = model || aliases[0] || "";

  const saveKey = (value: string) => {
    setApiKey(value);
    storage.setPlaygroundKey(value.trim());
  };

  const loadAttempts = async (
    requestId: string | null,
    base: Omit<RunInfo, "attempts" | "attemptsError">,
  ) => {
    setInfo({ ...base, attempts: null, attemptsError: null });
    if (!requestId) return;
    try {
      const attempts = await fetchAttempts(requestId);
      setInfo({ ...base, attempts, attemptsError: null });
    } catch (e) {
      setInfo({ ...base, attempts: null, attemptsError: e });
    }
  };

  const run = async (e: FormEvent) => {
    e.preventDefault();
    if (!user.trim() || !selectedModel || !apiKey.trim()) return;

    const controller = new AbortController();
    abortRef.current = controller;
    setRunning(true);
    setOutput("");
    setError(null);
    setStopped(false);
    setInfo(null);

    const messages = [
      ...(system.trim() ? [{ role: "system", content: system.trim() }] : []),
      { role: "user", content: user.trim() },
    ];
    const started = performance.now();
    let response: Response | null = null;

    try {
      response = await fetch("/v1/chat/completions", {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${apiKey.trim()}`,
        },
        body: JSON.stringify({ model: selectedModel, messages, stream }),
      });
      if (!response.ok) throw await errorFromResponse(response);

      if (stream) {
        for await (const event of readSSE(response, controller.signal)) {
          if (event.done) break;
          if (event.data.error) {
            // the upstream failed after it had started answering
            throw new ApiError(
              event.data.error.message,
              502,
              event.data.error.code ?? null,
            );
          }
          const piece = event.data.choices?.[0]?.delta?.content;
          if (piece) setOutput((prev) => prev + piece);
        }
      } else {
        const body = await response.json();
        setOutput(body.choices?.[0]?.message?.content ?? "");
      }
    } catch (err) {
      if (controller.signal.aborted) setStopped(true);
      else if (err instanceof TypeError)
        setError(new ApiError("Can't reach the gateway.", 0, "network_error"));
      else setError(err);
    } finally {
      setRunning(false);
      abortRef.current = null;
      if (response) {
        const requestId = response.headers.get("X-Gateway-Request-Id");
        loadAttempts(requestId, {
          requestId,
          deployment: response.headers.get("X-Gateway-Deployment"),
          upstreamModel: response.headers.get("X-Gateway-Upstream-Model"),
          clientLatencyMs: Math.round(performance.now() - started),
        });
      }
    }
  };

  const stop = () => abortRef.current?.abort();

  const final = info?.attempts?.find((a) => a.is_final) ?? null;
  const fallbacks = info?.attempts?.filter((a) => !a.is_final) ?? [];

  return (
    <div className="page">
      <header className="page-header">
        <h1>Playground</h1>
        <p className="muted">
          Send a prompt through the gateway and see which deployment answered.
        </p>
      </header>

      <div className="grid-2">
        <form className="card stack" onSubmit={run}>
          <label className="field">
            <span>Gateway API key</span>
            <input
              className="input mono"
              type="password"
              placeholder="gw-…"
              value={apiKey}
              onChange={(e) => saveKey(e.target.value)}
            />
            {!apiKey && (
              <small className="muted">
                Create one on the API keys page, or use the demo key from .env.
              </small>
            )}
          </label>

          <label className="field">
            <span>Model</span>
            {models.loading && !models.data ? (
              <Loading label="Loading models…" />
            ) : models.error ? (
              <ErrorBox error={models.error} onRetry={models.reload} />
            ) : !aliases.length ? (
              <Empty title="No models in the catalog" />
            ) : (
              <select
                className="input"
                value={selectedModel}
                onChange={(e) => setModel(e.target.value)}
              >
                {aliases.map((a) => (
                  <option key={a}>{a}</option>
                ))}
              </select>
            )}
          </label>

          <label className="field">
            <span>System message</span>
            <textarea
              className="input"
              rows={3}
              value={system}
              onChange={(e) => setSystem(e.target.value)}
            />
          </label>

          <label className="field">
            <span>User message</span>
            <textarea
              className="input"
              rows={5}
              placeholder="Ask something…"
              value={user}
              onChange={(e) => setUser(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.metaKey || e.ctrlKey))
                  run(e as unknown as FormEvent);
              }}
            />
          </label>

          <div className="row between">
            <label className="toggle">
              <input
                type="checkbox"
                checked={stream}
                onChange={(e) => setStream(e.target.checked)}
              />{" "}
              Stream
            </label>
            <div className="row">
              {running && stream && (
                <button type="button" className="btn danger" onClick={stop}>
                  Stop
                </button>
              )}
              <button
                className="btn primary"
                disabled={
                  running || !user.trim() || !selectedModel || !apiKey.trim()
                }
              >
                {running ? "Running…" : "Send"}
              </button>
            </div>
          </div>
        </form>

        <section className="card stack">
          <h2>Response</h2>
          {error != null && <ErrorBox error={error} />}
          {stopped && (
            <div className="notice">
              Stopped. The gateway cancelled the upstream request and logged the
              partial usage.
            </div>
          )}

          {running && !output ? (
            <Loading label="Waiting for the first token…" />
          ) : output ? (
            <div className="output">
              {output}
              {running && <span className="cursor" />}
            </div>
          ) : (
            !error &&
            !stopped && (
              <Empty title="Nothing yet">
                Write a message and press Send (Ctrl/Cmd + Enter).
              </Empty>
            )
          )}

          {info && (
            <div className="meta">
              {info.attempts === null &&
                !info.attemptsError &&
                info.requestId && <Loading label="Loading usage…" />}
              {info.attemptsError != null && (
                <ErrorBox error={info.attemptsError} />
              )}
              {final && (
                <dl className="meta-grid">
                  <div>
                    <dt>Provider</dt>
                    <dd>
                      {vendorOf(final.upstream_model)}{" "}
                      <span className="muted">via {final.provider}</span>
                    </dd>
                  </div>
                  <div>
                    <dt>Deployment</dt>
                    <dd>
                      <code>{final.deployment}</code>
                    </dd>
                  </div>
                  <div>
                    <dt>Tokens in / out</dt>
                    <dd>
                      {final.input_tokens} / {final.output_tokens}
                      {final.usage_estimated && (
                        <span className="muted"> (estimated)</span>
                      )}
                    </dd>
                  </div>
                  <div>
                    <dt>Cost</dt>
                    <dd>{formatCost(final.cost)}</dd>
                  </div>
                  <div>
                    <dt>Latency</dt>
                    <dd>
                      {final.latency_ms} ms{" "}
                      <span className="muted">
                        (browser: {info.clientLatencyMs} ms)
                      </span>
                    </dd>
                  </div>
                  <div>
                    <dt>Status</dt>
                    <dd>
                      <StatusBadge status={final.status} />
                    </dd>
                  </div>
                </dl>
              )}
              {fallbacks.length > 0 && (
                <div className="fallbacks">
                  <strong>Fell back from:</strong>
                  <ul>
                    {fallbacks.map((a) => (
                      <li key={a.id}>
                        <code>{a.deployment}</code> — HTTP {a.status_code}:{" "}
                        {a.error}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
