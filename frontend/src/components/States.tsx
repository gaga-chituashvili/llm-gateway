import { ReactNode, useState } from "react";
import { ApiError } from "../api";

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div className="state">
      <span className="spinner" aria-hidden /> {label}
    </div>
  );
}

export function Empty({
  title,
  children,
}: {
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="state empty">
      <strong>{title}</strong>
      {children && <div className="muted">{children}</div>}
    </div>
  );
}

export function ErrorBox({
  error,
  onRetry,
}: {
  error: unknown;
  onRetry?: () => void;
}) {
  const message = error instanceof Error ? error.message : String(error);
  const status =
    error instanceof ApiError && error.status ? `HTTP ${error.status}` : null;
  const code = error instanceof ApiError ? error.code : null;
  return (
    <div className="error-box" role="alert">
      <div>
        <strong>Something went wrong</strong>
        {(status || code) && (
          <span className="muted">
            {" "}
            · {[status, code].filter(Boolean).join(" · ")}
          </span>
        )}
      </div>
      <div>{message}</div>
      {onRetry && (
        <button className="btn small" onClick={onRetry}>
          Try again
        </button>
      )}
    </div>
  );
}

export function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      // clipboard API needs https or localhost, fall back to the old way
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand("copy");
      area.remove();
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <button className="btn small" onClick={copy} type="button">
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

export function StatusBadge({ status }: { status: string }) {
  return (
    <span className={`badge badge-${status}`}>{status.replace("_", " ")}</span>
  );
}
