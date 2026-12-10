import { FormEvent, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api, CreatedKey, formatDate, storage } from "../api";
import {
  CopyButton,
  Empty,
  ErrorBox,
  Loading,
  StatusBadge,
} from "../components/States";
import { useAsync } from "../useAsync";

export default function KeysPage() {
  const { data, error, loading, reload } = useAsync(() => api.listKeys(), []);
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<unknown>(null);
  const [created, setCreated] = useState<CreatedKey | null>(null);
  const [revoking, setRevoking] = useState<string | null>(null);
  const [revokeError, setRevokeError] = useState<unknown>(null);
  const navigate = useNavigate();

  const create = async (e: FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    setCreating(true);
    setCreateError(null);
    try {
      const key = await api.createKey(name.trim());
      setCreated(key);
      setName("");
      reload();
    } catch (err) {
      setCreateError(err);
    } finally {
      setCreating(false);
    }
  };

  const revoke = async (id: string, keyName: string) => {
    if (
      !window.confirm(
        `Revoke "${keyName}"? Apps using it will stop working right away.`,
      )
    )
      return;
    setRevoking(id);
    setRevokeError(null);
    try {
      await api.revokeKey(id);
      reload();
    } catch (err) {
      setRevokeError(err);
    } finally {
      setRevoking(null);
    }
  };

  const openInPlayground = (key: string) => {
    storage.setPlaygroundKey(key);
    navigate("/playground");
  };

  return (
    <div className="page">
      <header className="page-header">
        <h1>API keys</h1>
        <p className="muted">
          Keys that clients use to call the gateway. The secret is shown only
          once.
        </p>
      </header>

      <section className="card">
        <form className="row" onSubmit={create}>
          <input
            className="input grow"
            placeholder="Key name, e.g. mobile-app"
            value={name}
            maxLength={100}
            onChange={(e) => setName(e.target.value)}
          />
          <button className="btn primary" disabled={creating || !name.trim()}>
            {creating ? "Creating…" : "Create key"}
          </button>
        </form>
        {createError != null && <ErrorBox error={createError} />}

        {created && (
          <div className="secret-box">
            <div>
              <strong>Key "{created.name}" created.</strong> Copy it now, you
              won't be able to see it again.
            </div>
            <div className="row">
              <code className="secret grow">{created.key}</code>
              <CopyButton text={created.key} />
              <button
                className="btn small"
                onClick={() => openInPlayground(created.key)}
              >
                Use in playground
              </button>
              <button
                className="btn small ghost"
                onClick={() => setCreated(null)}
              >
                Done
              </button>
            </div>
          </div>
        )}
      </section>

      <section className="card">
        {revokeError != null && <ErrorBox error={revokeError} />}
        {loading && !data ? (
          <Loading label="Loading keys…" />
        ) : error ? (
          <ErrorBox error={error} onRetry={reload} />
        ) : !data?.data.length ? (
          <Empty title="No API keys yet">Create the first one above.</Empty>
        ) : (
          <div className="table-scroll">
            <table className="table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Key</th>
                  <th className="hide-sm">Created</th>
                  <th className="hide-sm">Last used</th>
                  <th>Status</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {data.data.map((key) => (
                  <tr key={key.id} className={key.revoked_at ? "dim" : ""}>
                    <td>{key.name}</td>
                    <td>
                      <code className="nowrap">{key.prefix}…</code>
                    </td>
                    <td className="hide-sm">{formatDate(key.created_at)}</td>
                    <td className="hide-sm">
                      {key.last_used_at ? (
                        formatDate(key.last_used_at)
                      ) : (
                        <span className="muted">never</span>
                      )}
                    </td>
                    <td>
                      <StatusBadge
                        status={key.revoked_at ? "revoked" : "active"}
                      />
                    </td>
                    <td className="right">
                      {!key.revoked_at && (
                        <button
                          className="btn small danger"
                          disabled={revoking === key.id}
                          onClick={() => revoke(key.id, key.name)}
                        >
                          {revoking === key.id ? "Revoking…" : "Revoke"}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
