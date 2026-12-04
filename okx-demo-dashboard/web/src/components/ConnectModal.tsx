import { useState } from "react";
import { KeyRound, ShieldCheck, Trash2, X } from "lucide-react";
import { api, ConfigStatus } from "../api";

interface ConnectModalProps {
  open: boolean;
  status: ConfigStatus | null;
  onClose: () => void;
  onUpdated: (status: ConfigStatus) => void;
}

export function ConnectModal({ open, status, onClose, onUpdated }: ConnectModalProps) {
  const [site, setSite] = useState(status?.site || "全球站 · www.okx.com");
  const [apiKey, setApiKey] = useState("");
  const [secret, setSecret] = useState("");
  const [passphrase, setPassphrase] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");

  if (!open) return null;

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setSuccess("");
    setLoading(true);
    try {
      const res = await api.saveCredentials({ site, api_key: apiKey, secret, passphrase });
      setSuccess(`连接成功！模拟盘总权益 $${res.total_eq_usd.toLocaleString()}，凭证已安全保存到本机 .env`);
      onUpdated(res.status);
      setApiKey("");
      setSecret("");
      setPassphrase("");
      setTimeout(onClose, 900);
    } catch (err) {
      setError(err instanceof Error ? err.message : "连接失败");
    } finally {
      setLoading(false);
    }
  };

  const handleClear = async () => {
    setError("");
    setLoading(true);
    try {
      const res = await api.clearCredentials();
      onUpdated(res.status);
      setSuccess("已清除本机保存的模拟盘凭证。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "清除失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-xs p-4">
      <div className="card w-full max-w-lg p-6 shadow-2xl">
        <div className="flex items-center justify-between mb-4">
          <div className="flex items-center gap-2.5">
            <div className="p-2 rounded-lg bg-teal-500/15 text-teal-400">
              <KeyRound className="w-5 h-5" />
            </div>
            <div>
              <h2 className="text-lg font-semibold">连接 OKX 模拟盘账户</h2>
              <p className="text-xs text-[var(--text-secondary)]">
                凭证仅保存在本机 <code>.env</code>（已加入 .gitignore，不会推送到 GitHub）
              </p>
            </div>
          </div>
          <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-[var(--bg-subtle)] cursor-pointer">
            <X className="w-5 h-5" />
          </button>
        </div>

        {status?.configured && (
          <div className="subtle-box p-3 mb-4 flex items-center justify-between text-sm">
            <div className="flex items-center gap-2">
              <ShieldCheck className="w-4 h-4 text-emerald-400" />
              <span>
                已连接 <strong>{status.site}</strong>（Key: <code className="tabular-nums">{status.key_masked}</code>）
              </span>
            </div>
            <button
              type="button"
              onClick={handleClear}
              disabled={loading}
              className="inline-flex items-center gap-1 text-xs text-rose-400 hover:text-rose-300 cursor-pointer"
            >
              <Trash2 className="w-3.5 h-3.5" />
              断开并清除
            </button>
          </div>
        )}

        <form onSubmit={handleSave} className="space-y-3.5">
          <div>
            <label className="block text-xs text-[var(--text-secondary)] mb-1">OKX 账号所属站点</label>
            <select
              value={site}
              onChange={(e) => setSite(e.target.value)}
              className="w-full rounded-lg px-3 py-2 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)] focus:outline-none focus:border-teal-500"
            >
              {(status?.sites || ["全球站 · www.okx.com", "欧洲站 · my.okx.com", "美国站 · app.okx.com"]).map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </div>

          <div>
            <label className="block text-xs text-[var(--text-secondary)] mb-1">Demo API Key</label>
            <input
              type="password"
              required
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder="输入模拟盘 API Key"
              className="w-full rounded-lg px-3 py-2 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)] focus:outline-none focus:border-teal-500"
            />
          </div>

          <div>
            <label className="block text-xs text-[var(--text-secondary)] mb-1">Secret Key</label>
            <input
              type="password"
              required
              value={secret}
              onChange={(e) => setSecret(e.target.value)}
              placeholder="输入模拟盘 Secret Key"
              className="w-full rounded-lg px-3 py-2 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)] focus:outline-none focus:border-teal-500"
            />
          </div>

          <div>
            <label className="block text-xs text-[var(--text-secondary)] mb-1">Passphrase（创建 API 时设置的密码）</label>
            <input
              type="password"
              required
              value={passphrase}
              onChange={(e) => setPassphrase(e.target.value)}
              placeholder="输入 Passphrase"
              className="w-full rounded-lg px-3 py-2 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)] focus:outline-none focus:border-teal-500"
            />
          </div>

          {error && <div className="p-2.5 rounded-lg bg-rose-500/15 text-rose-400 text-xs">{error}</div>}
          {success && <div className="p-2.5 rounded-lg bg-emerald-500/15 text-emerald-400 text-xs">{success}</div>}

          <div className="text-xs text-[var(--text-muted)] leading-relaxed pt-1">
            获取路径：OKX 网页版 → 交易 → 模拟交易 → 个人中心 → 创建模拟盘 API Key（仅勾选「读取」和「交易」，切勿勾选提现）。
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 text-sm rounded-lg border border-[var(--border-card)] hover:bg-[var(--bg-subtle)] cursor-pointer"
            >
              取消
            </button>
            <button
              type="submit"
              disabled={loading}
              className="px-4 py-2 text-sm font-medium rounded-lg bg-teal-600 hover:bg-teal-500 text-white disabled:opacity-50 cursor-pointer"
            >
              {loading ? "正在验证连接…" : "验证并保存到本机"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
