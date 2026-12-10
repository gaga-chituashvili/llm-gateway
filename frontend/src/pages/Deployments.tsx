import { useEffect, useState } from "react";
import { api, Deployment } from "../api";
import { Empty, ErrorBox, Loading, StatusBadge } from "../components/States";
import { useAsync } from "../useAsync";

const FAULT_OPTIONS = [
  { label: "HTTP 503", value: { status_code: 503 } },
  { label: "HTTP 429", value: { status_code: 429 } },
  { label: "HTTP 502", value: { status_code: 502 } },
  { label: "Timeout", value: { timeout: true } },
  { label: "HTTP 400 (no fallback)", value: { status_code: 400 } },
];

export default function DeploymentsPage() {
  const { data, error, loading, reload } = useAsync(
    () => api.deployments(),
    [],
  );
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [choice, setChoice] = useState<Record<string, number>>({});

  // breaker state changes on its own (cooldown), keep it fresh
  useEffect(() => {
    const timer = setInterval(reload, 5000);
    return () => clearInterval(timer);
  }, [reload]);

  const act = async (name: string, action: () => Promise<unknown>) => {
    setBusy(name);
    setActionError(null);
    try {
      await action();
      await reload();
    } catch (e) {
      setActionError(e);
    } finally {
      setBusy(null);
    }
  };

  const grouped = (data?.data ?? []).reduce<Record<string, Deployment[]>>(
    (acc, d) => {
      (acc[d.alias] ??= []).push(d);
      return acc;
    },
    {},
  );

  return (
    <div className="page">
      <header className="page-header">
        <h1>Deployments</h1>
        <p className="muted">
          Catalog order, circuit breaker state and fault injection. Inject a
          fault to watch the gateway fall back on real traffic.
        </p>
      </header>

      {actionError != null && <ErrorBox error={actionError} />}

      {loading && !data ? (
        <section className="card">
          <Loading label="Loading deployments…" />
        </section>
      ) : error && !data ? (
        <section className="card">
          <ErrorBox error={error} onRetry={reload} />
        </section>
      ) : !data?.data.length ? (
        <section className="card">
          <Empty title="The catalog has no deployments" />
        </section>
      ) : (
        Object.entries(grouped).map(([alias, deps]) => (
          <section className="card" key={alias}>
            <h2>
              <code>{alias}</code>
            </h2>
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Deployment</th>
                    <th className="right hide-sm">$ / 1M in · out</th>
                    <th>Health</th>
                    <th>Fault</th>
                  </tr>
                </thead>
                <tbody>
                  {deps.map((d) => (
                    <tr key={d.name}>
                      <td>{d.position}</td>
                      <td>
                        <code className="nowrap">{d.name}</code>
                        <div className="sub">{d.upstream_model}</div>
                      </td>
                      <td className="right nowrap hide-sm">
                        {d.input_price_per_1m} · {d.output_price_per_1m}
                      </td>
                      <td>
                        <StatusBadge status={d.breaker} />
                        <div className="sub">
                          {d.total_successes} ok / {d.total_failures} failed
                          {d.retry_in_seconds != null &&
                            ` · retry in ${Math.ceil(d.retry_in_seconds)}s`}
                        </div>
                        {d.breaker !== "closed" && (
                          <button
                            className="btn small ghost"
                            disabled={busy === d.name}
                            onClick={() =>
                              act(d.name, () => api.resetBreaker(d.name))
                            }
                          >
                            Reset
                          </button>
                        )}
                      </td>
                      <td className="nowrap">
                        {d.fault ? (
                          <>
                            <span className="tag warn">
                              {d.fault.timeout
                                ? "timeout"
                                : `HTTP ${d.fault.status_code}`}
                              {d.fault.remaining != null &&
                                ` ×${d.fault.remaining}`}
                            </span>
                            <button
                              className="btn small"
                              disabled={busy === d.name}
                              onClick={() =>
                                act(d.name, () => api.clearFault(d.name))
                              }
                            >
                              Clear
                            </button>
                          </>
                        ) : (
                          <div className="row">
                            <select
                              className="input small"
                              value={choice[d.name] ?? 0}
                              onChange={(e) =>
                                setChoice({
                                  ...choice,
                                  [d.name]: Number(e.target.value),
                                })
                              }
                            >
                              {FAULT_OPTIONS.map((o, i) => (
                                <option key={o.label} value={i}>
                                  {o.label}
                                </option>
                              ))}
                            </select>
                            <button
                              className="btn small"
                              disabled={busy === d.name}
                              onClick={() =>
                                act(d.name, () =>
                                  api.setFault(
                                    d.name,
                                    FAULT_OPTIONS[choice[d.name] ?? 0].value,
                                  ),
                                )
                              }
                            >
                              Inject
                            </button>
                          </div>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        ))
      )}
    </div>
  );
}
