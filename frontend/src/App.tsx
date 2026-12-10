import { FormEvent, lazy, Suspense, useState } from "react";
import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import { api, storage } from "./api";
import { ErrorBox, Loading } from "./components/States";
import KeysPage from "./pages/Keys";
import PlaygroundPage from "./pages/Playground";

// the charting library is big, only load it with the pages that need it
const UsagePage = lazy(() => import("./pages/Usage"));
const DeploymentsPage = lazy(() => import("./pages/Deployments"));

function Login({ onLogin }: { onLogin: (token: string) => void }) {
  const [token, setToken] = useState("");
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setChecking(true);
    setError(null);
    try {
      await api.checkAdmin(token.trim());
      onLogin(token.trim());
    } catch (err) {
      setError(err);
    } finally {
      setChecking(false);
    }
  };

  return (
    <div className="login">
      <form className="card stack" onSubmit={submit}>
        <h1>LLM Gateway</h1>
        <p className="muted">
          Enter the admin token (ADMIN_TOKEN in .env, or the one the seed script
          printed).
        </p>
        <input
          className="input mono"
          type="password"
          autoFocus
          placeholder="gwadm-…"
          value={token}
          onChange={(e) => setToken(e.target.value)}
        />
        {error != null && <ErrorBox error={error} />}
        <button className="btn primary" disabled={!token.trim() || checking}>
          {checking ? "Checking…" : "Open console"}
        </button>
      </form>
    </div>
  );
}

export default function App() {
  const [token, setToken] = useState(storage.adminToken());

  if (!token) {
    return (
      <Login
        onLogin={(t) => {
          storage.setAdminToken(t);
          setToken(t);
        }}
      />
    );
  }

  const logout = () => {
    storage.setAdminToken("");
    setToken("");
  };

  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand">LLM Gateway</div>
        <nav>
          <NavLink to="/keys">API keys</NavLink>
          <NavLink to="/playground">Playground</NavLink>
          <NavLink to="/usage">Usage</NavLink>
          <NavLink to="/deployments">Deployments</NavLink>
        </nav>
        <button className="btn ghost small logout" onClick={logout}>
          Sign out
        </button>
      </aside>
      <main className="content">
        <Suspense fallback={<Loading />}>
          <Routes>
            <Route path="/keys" element={<KeysPage />} />
            <Route path="/playground" element={<PlaygroundPage />} />
            <Route path="/usage" element={<UsagePage />} />
            <Route path="/deployments" element={<DeploymentsPage />} />
            <Route path="*" element={<Navigate to="/usage" replace />} />
          </Routes>
        </Suspense>
      </main>
    </div>
  );
}
