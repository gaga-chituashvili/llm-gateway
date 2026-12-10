import { useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, formatCost, formatDate, formatNumber, vendorOf } from "../api";
import { Empty, ErrorBox, Loading, StatusBadge } from "../components/States";
import { useAsync } from "../useAsync";

function isoDay(offsetDays = 0): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() + offsetDays);
  return d.toISOString().slice(0, 10);
}

type Metric = "cost" | "requests";

export default function UsagePage() {
  const [start, setStart] = useState(isoDay(-6));
  const [end, setEnd] = useState(isoDay());
  const [metric, setMetric] = useState<Metric>("cost");

  const [keyFilter, setKeyFilter] = useState("");
  const [modelFilter, setModelFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");

  const rangeInvalid = start > end;

  const usage = useAsync(
    () =>
      rangeInvalid
        ? Promise.resolve(null)
        : api.usage({ start, end, group_by: "day" }),
    [start, end, rangeInvalid],
  );
  const requests = useAsync(
    () =>
      rangeInvalid
        ? Promise.resolve(null)
        : api.requests({
            start,
            end,
            key_id: keyFilter,
            model: modelFilter,
            status: statusFilter,
            limit: 100,
          }),
    [start, end, keyFilter, modelFilter, statusFilter, rangeInvalid],
  );
  const keys = useAsync(() => api.listKeys(), []);
  const deployments = useAsync(() => api.deployments(), []);
  const aliases = useMemo(
    () =>
      Array.from(new Set((deployments.data?.data ?? []).map((d) => d.alias))),
    [deployments.data],
  );

  const chartData = useMemo(
    () =>
      (usage.data?.series ?? []).map((s) => ({
        day: s.bucket.slice(5),
        cost: Number(s.cost),
        requests: s.requests,
      })),
    [usage.data],
  );

  const totals = usage.data?.totals;
  const errorRate =
    totals && totals.requests ? (totals.errors / totals.requests) * 100 : 0;

  return (
    <div className="page">
      <header className="page-header row between wrap">
        <div>
          <h1>Usage</h1>
          <p className="muted">
            Requests, tokens and cost through the gateway (dates in UTC).
          </p>
        </div>
        <div className="row">
          <label className="field inline">
            <span>From</span>
            <input
              className="input"
              type="date"
              value={start}
              max={end}
              onChange={(e) => setStart(e.target.value)}
            />
          </label>
          <label className="field inline">
            <span>To</span>
            <input
              className="input"
              type="date"
              value={end}
              min={start}
              onChange={(e) => setEnd(e.target.value)}
            />
          </label>
          <button
            className="btn"
            onClick={() => {
              usage.reload();
              requests.reload();
            }}
          >
            Refresh
          </button>
        </div>
      </header>

      {rangeInvalid && (
        <ErrorBox
          error={new Error("The start date must be before the end date.")}
        />
      )}

      {usage.loading && !usage.data ? (
        <section className="card">
          <Loading label="Loading usage…" />
        </section>
      ) : usage.error ? (
        <section className="card">
          <ErrorBox error={usage.error} onRetry={usage.reload} />
        </section>
      ) : totals ? (
        <>
          <section className="stats">
            <div className="stat">
              <span>Requests</span>
              <strong>{formatNumber(totals.requests)}</strong>
              <small className="muted">
                {totals.attempts - totals.requests} fallback attempts
              </small>
            </div>
            <div className="stat">
              <span>Tokens</span>
              <strong>
                {formatNumber(totals.input_tokens + totals.output_tokens)}
              </strong>
              <small className="muted">
                {formatNumber(totals.input_tokens)} in ·{" "}
                {formatNumber(totals.output_tokens)} out
              </small>
            </div>
            <div className="stat">
              <span>Cost</span>
              <strong>{formatCost(totals.cost)}</strong>
            </div>
            <div className="stat">
              <span>Error rate</span>
              <strong>{errorRate.toFixed(1)}%</strong>
              <small className="muted">{totals.errors} failed requests</small>
            </div>
          </section>

          <section className="card">
            <div className="row between">
              <h2>{metric === "cost" ? "Cost per day" : "Requests per day"}</h2>
              <div className="segmented">
                <button
                  className={metric === "cost" ? "active" : ""}
                  onClick={() => setMetric("cost")}
                >
                  Cost
                </button>
                <button
                  className={metric === "requests" ? "active" : ""}
                  onClick={() => setMetric("requests")}
                >
                  Requests
                </button>
              </div>
            </div>
            {totals.requests === 0 ? (
              <Empty title="No requests in this period">
                Send something from the playground to see it here.
              </Empty>
            ) : (
              <div className="chart">
                <ResponsiveContainer width="100%" height={260}>
                  <BarChart
                    data={chartData}
                    margin={{ top: 8, right: 8, left: 8, bottom: 0 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="day" tickLine={false} />
                    <YAxis
                      tickLine={false}
                      width={84}
                      allowDecimals={metric === "cost"}
                      tickFormatter={(v) =>
                        metric === "cost" ? formatCost(v) : String(v)
                      }
                    />
                    <Tooltip
                      formatter={(v) =>
                        metric === "cost" ? formatCost(Number(v)) : String(v)
                      }
                    />
                    <Bar
                      dataKey={metric}
                      fill="#4f46e5"
                      radius={[4, 4, 0, 0]}
                    />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </section>

          <section className="card">
            <h2>Error rate per provider</h2>
            {!usage.data?.providers.length ? (
              <Empty title="No upstream calls in this period" />
            ) : (
              <div className="table-scroll">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Provider</th>
                      <th className="right">Attempts</th>
                      <th className="right">Errors</th>
                      <th>Error rate</th>
                    </tr>
                  </thead>
                  <tbody>
                    {usage.data.providers.map((p) => (
                      <tr key={p.provider}>
                        <td>{p.provider}</td>
                        <td className="right">{p.attempts}</td>
                        <td className="right">{p.errors}</td>
                        <td>
                          <div className="bar-cell">
                            <div
                              className="bar"
                              style={{
                                width: `${Math.max(p.error_rate * 100, 1)}%`,
                              }}
                            />
                            <span>{(p.error_rate * 100).toFixed(1)}%</span>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      ) : null}

      <section className="card">
        <div className="row between wrap">
          <h2>Recent requests</h2>
          <div className="row wrap">
            <select
              className="input"
              value={keyFilter}
              onChange={(e) => setKeyFilter(e.target.value)}
            >
              <option value="">All keys</option>
              {(keys.data?.data ?? []).map((k) => (
                <option key={k.id} value={k.id}>
                  {k.name}
                </option>
              ))}
            </select>
            <select
              className="input"
              value={modelFilter}
              onChange={(e) => setModelFilter(e.target.value)}
            >
              <option value="">All models</option>
              {aliases.map((a) => (
                <option key={a}>{a}</option>
              ))}
            </select>
            <select
              className="input"
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
            >
              <option value="">Any status</option>
              <option value="success">Success</option>
              <option value="error">Error</option>
              <option value="cancelled">Cancelled</option>
            </select>
          </div>
        </div>

        {requests.loading && !requests.data ? (
          <Loading label="Loading requests…" />
        ) : requests.error ? (
          <ErrorBox error={requests.error} onRetry={requests.reload} />
        ) : !requests.data?.data.length ? (
          <Empty title="No requests match these filters" />
        ) : (
          <div className="table-scroll">
            <table className="table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th className="hide-sm">Key</th>
                  <th>Model</th>
                  <th>Served by</th>
                  <th className="right">Tokens</th>
                  <th className="right">Cost</th>
                  <th className="right hide-sm">Latency</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {requests.data.data.map((r) => (
                  <tr key={r.id} title={r.error ?? undefined}>
                    <td className="nowrap">{formatDate(r.created_at)}</td>
                    <td className="hide-sm">
                      {r.api_key_name ?? <span className="muted">deleted</span>}
                    </td>
                    <td>
                      {r.model}
                      {r.stream && <span className="tag">stream</span>}
                    </td>
                    <td>
                      {vendorOf(r.upstream_model)}
                      <div className="sub nowrap">{r.deployment}</div>
                      {r.attempt > 1 && (
                        <span className="tag warn">
                          fallback ×{r.attempt - 1}
                        </span>
                      )}
                    </td>
                    <td className="right nowrap">
                      {r.input_tokens} / {r.output_tokens}
                      {r.usage_estimated && <span className="muted">*</span>}
                    </td>
                    <td className="right nowrap">{formatCost(r.cost)}</td>
                    <td className="right nowrap hide-sm">{r.latency_ms} ms</td>
                    <td>
                      <StatusBadge status={r.status} />
                      {r.status !== "success" && (
                        <span className="muted small"> {r.status_code}</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="muted small">
              * estimated tokens (upstream sent no usage). Hover a row to see
              its error.
            </p>
          </div>
        )}
      </section>
    </div>
  );
}
