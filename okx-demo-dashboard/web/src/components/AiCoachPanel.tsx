import { useEffect, useState } from "react";
import { AlertTriangle, Brain, KeyRound, Play, RefreshCw, Save, ShieldCheck } from "lucide-react";
import { AiModelCap, AiReviewStatus, api } from "../api";

interface AiCoachPanelProps {
  initial?: AiReviewStatus;
  onParamsMayHaveUpdated?: () => void;
}

export function AiCoachPanel({ initial, onParamsMayHaveUpdated }: AiCoachPanelProps) {
  const [ai, setAi] = useState<AiReviewStatus | null>(initial || null);
  const [mode, setMode] = useState<"off" | "manual" | "auto">(initial?.config.mode || (initial?.config.enabled ? "auto" : "manual"));
  const [provider, setProvider] = useState(initial?.config.provider || "openai");
  const [baseUrl, setBaseUrl] = useState(initial?.config.base_url || "");
  const [model, setModel] = useState(initial?.config.model || "gpt-6.2-astra");
  const [effort, setEffort] = useState(initial?.config.reasoning_effort || "high");
  const [intervalHours, setIntervalHours] = useState(initial?.config.interval_hours || 6);
  const [dailyLimit, setDailyLimit] = useState(initial?.config.daily_limit ?? 0);
  const [autoApply, setAutoApply] = useState(initial?.config.auto_apply ?? true);

  // Key & auto-detect box
  const [showKeyBox, setShowKeyBox] = useState(false);
  const [probeProvider, setProbeProvider] = useState("auto");
  const [probeKey, setProbeKey] = useState("");
  const [probeBaseUrl, setProbeBaseUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [tip, setTip] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const syncFromStatus = (st: AiReviewStatus) => {
    setAi(st);
    setMode(st.config.mode || (st.config.enabled ? "auto" : "manual"));
    setProvider(st.config.provider);
    setBaseUrl(st.config.base_url);
    setModel(st.config.model);
    setEffort(st.config.reasoning_effort);
    setIntervalHours(st.config.interval_hours);
    setDailyLimit(st.config.daily_limit);
    setAutoApply(st.config.auto_apply);
  };

  const load = async () => {
    try {
      const st = await api.getAiStatus();
      syncFromStatus(st);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    load();
    const timer = window.setInterval(async () => {
      try {
        const st = await api.getAiStatus();
        setAi((prev) => {
          if (prev && st.last_review_bj && st.last_review_bj !== prev.last_review_bj) {
            onParamsMayHaveUpdated?.();
          }
          return st;
        });
      } catch {
        // ignore background poll errors
      }
    }, 30000);
    return () => window.clearInterval(timer);
  }, []);

  const selectedModelCap: AiModelCap | undefined =
    ai?.models.find((m) => m.id === model) || ai?.current_model_cap;

  const handleModelChange = (nextModel: string) => {
    setModel(nextModel);
    const cap = ai?.models.find((m) => m.id === nextModel);
    if (cap) {
      if (cap.reasoning_mode === "effort") {
        setEffort("high");
      } else if (cap.reasoning_mode === "fixed_reasoning") {
        setEffort("high");
      } else {
        setEffort("standard");
      }
    }
  };

  const handleProbeKey = async () => {
    setBusy(true);
    setTip(null);
    try {
      const st = await api.probeAiKey({
        api_key: probeKey.trim(),
        provider: probeProvider,
        base_url: probeProvider === "custom" ? probeBaseUrl.trim() : "",
      });
      syncFromStatus(st);
      setProbeKey("");
      setShowKeyBox(false);
      setTip({
        kind: "ok",
        text: st.detected_message || `已识别 ${st.config.provider_name}，发现 ${st.models.length} 个可用模型。`,
      });
    } catch (e) {
      setTip({ kind: "err", text: e instanceof Error ? e.message : "自动识别失败" });
    } finally {
      setBusy(false);
    }
  };

  const handleSaveCfg = async (overrideMode?: "off" | "manual" | "auto") => {
    const nextMode = overrideMode ?? mode;
    setMode(nextMode);
    setBusy(true);
    setTip(null);
    try {
      const st = await api.updateAiConfig({
        mode: nextMode,
        enabled: nextMode === "auto",
        provider,
        base_url: baseUrl,
        model,
        reasoning_effort: effort,
        interval_hours: intervalHours,
        daily_limit: dailyLimit,
        auto_apply: autoApply,
      });
      syncFromStatus(st);
      const modeLabel = nextMode === "auto" ? "定时自动复盘已开启" : nextMode === "manual" ? "已切换为仅手动模式" : "AI 复盘已关闭";
      setTip({ kind: "ok", text: overrideMode ? `${modeLabel}（已立即生效）` : "AI 模型、强度与复盘设置已保存。" });
    } catch (e) {
      setTip({ kind: "err", text: e instanceof Error ? e.message : "保存失败" });
    } finally {
      setBusy(false);
    }
  };

  const handleReviewNow = async () => {
    setBusy(true);
    setTip(null);
    try {
      const st = await api.triggerAiReview();
      syncFromStatus(st);
      setTip({ kind: "ok", text: "AI 深度复盘优化已完成，已自动择优生效并同步下方策略表单与回测图！" });
      onParamsMayHaveUpdated?.();
    } catch (e) {
      setTip({ kind: "err", text: e instanceof Error ? e.message : "复盘调用失败" });
      await load();
    } finally {
      setBusy(false);
    }
  };

  const handleApplyLog = async (logId: number) => {
    setBusy(true);
    setTip(null);
    try {
      const st = await api.applyAiSuggestion(logId);
      syncFromStatus(st);
      setTip({ kind: "ok", text: "已手动应用该次 AI 建议参数，下方表单与正在运行的旗舰策略已同步更新！" });
      onParamsMayHaveUpdated?.();
    } catch (e) {
      setTip({ kind: "err", text: e instanceof Error ? e.message : "应用失败" });
    } finally {
      setBusy(false);
    }
  };

  const q = ai?.quota;

  return (
    <div className="card p-5 space-y-4 border-l-4 border-l-violet-500">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="font-bold text-base flex flex-wrap items-center gap-2">
            <Brain className="w-4 h-4 text-violet-400" />
            <span>AI 深度复盘优化（支持任意厂商 Key 自动识别）</span>
            {ai?.config.provider_name && (
              <span className="text-[11px] font-medium px-2 py-0.5 rounded-full bg-violet-500/15 text-violet-300">
                当前：{ai.config.provider_name} · {model}
              </span>
            )}
          </h2>
          <p className="text-xs text-[var(--text-secondary)] mt-0.5 flex items-center gap-1.5">
            <ShieldCheck className="w-3.5 h-3.5 text-emerald-400 shrink-0" />
            平时每 10 秒盯盘和买卖 <strong>0 调用 AI</strong>；只要执行一次复盘（手动或定时），就会自动结合 14 组本地回测择优并生效策略。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setShowKeyBox((v) => !v)}
            className="px-3 py-1.5 rounded-lg border border-violet-500/40 bg-violet-500/10 hover:bg-violet-500/20 text-violet-300 text-xs font-medium inline-flex items-center gap-1 cursor-pointer"
          >
            <KeyRound className="w-3.5 h-3.5" />
            {ai?.ai_key.configured ? `更换 AI / 识别模型 (${ai.ai_key.key_masked})` : "填任意 AI Key 自动识别"}
          </button>

          <button
            type="button"
            disabled={busy || ai?.running || mode === "off"}
            onClick={handleReviewNow}
            title={mode === "off" ? "请先切换到「仅手动」或「定时自动」" : "立即用当前 AI 模型深度复盘一次"}
            className="px-4 py-1.5 rounded-lg bg-violet-600 hover:bg-violet-500 text-white text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
          >
            <Play className="w-3.5 h-3.5" />
            {busy || ai?.running ? "AI 深度复盘分析中…" : "立即 AI 深度复盘一次"}
          </button>
        </div>
      </div>

      {/* Explicit 3-State Mode Switch (Off / Manual / Auto) + Live Status Strip */}
      <div className="subtle-box p-3.5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="text-xs font-semibold text-[var(--text-secondary)]">复盘运行模式：</span>
          <div className="inline-flex rounded-lg bg-[var(--bg-card)] p-0.5 border border-[var(--border-card)] text-xs">
            {(
              [
                { id: "off", label: "已关闭", activeCls: "bg-slate-600 text-white" },
                { id: "manual", label: "仅手动", activeCls: "bg-sky-600 text-white" },
                { id: "auto", label: "定时自动", activeCls: "bg-emerald-600 text-white" },
              ] as const
            ).map((opt) => (
              <button
                key={opt.id}
                type="button"
                disabled={busy}
                onClick={() => handleSaveCfg(opt.id)}
                className={`px-3 py-1.5 rounded-md font-semibold cursor-pointer transition ${
                  mode === opt.id ? opt.activeCls : "text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-2 text-xs">
          <span
            className={`inline-block w-2.5 h-2.5 rounded-full ${
              mode === "auto" && !ai?.paused_reason
                ? "bg-emerald-400 animate-pulse"
                : mode === "manual"
                ? "bg-sky-400"
                : "bg-slate-500"
            }`}
          />
          <span className="font-semibold">
            {mode === "auto" && !ai?.paused_reason
              ? `定时自动运行中（每 ${intervalHours} 小时 1 次）`
              : mode === "manual"
              ? "仅手动模式（定时已关闭，点右上角按钮才复盘）"
              : mode === "off"
              ? "AI 复盘已彻底关闭（0 调用）"
              : "定时自动已暂停"}
          </span>
          {ai?.countdown_text && mode === "auto" && !ai?.paused_reason && (
            <span className="text-[var(--text-secondary)] tabular-nums">· {ai.countdown_text}</span>
          )}
        </div>
      </div>

      {/* Universal Provider & Key Auto-Detect Box */}
      {showKeyBox && (
        <div className="subtle-box p-4 space-y-3 border-violet-500/30">
          <div className="text-xs font-semibold text-violet-300">
            粘贴任意平台 Key（DeepSeek / OpenAI / Gemini / Claude / OpenRouter / 硅基流动 / 百炼 / Kimi / 中转站）
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-12 gap-2.5 text-xs">
            <div className="sm:col-span-3">
              <label className="block text-[11px] text-[var(--text-muted)] mb-1">AI 平台</label>
              <select
                value={probeProvider}
                onChange={(e) => setProbeProvider(e.target.value)}
                className="w-full rounded-lg px-2.5 py-2 bg-[var(--bg-card)] border border-[var(--border-card)]"
              >
                {(ai?.providers || [
                  { id: "auto", name: "自动识别厂商", base_url: "" },
                  { id: "deepseek", name: "DeepSeek", base_url: "" },
                  { id: "openai", name: "OpenAI", base_url: "" },
                  { id: "gemini", name: "Google Gemini", base_url: "" },
                  { id: "openrouter", name: "OpenRouter", base_url: "" },
                  { id: "anthropic", name: "Anthropic Claude", base_url: "" },
                  { id: "siliconflow", name: "硅基流动 SiliconFlow", base_url: "" },
                  { id: "dashscope", name: "阿里云百炼 (通义千问)", base_url: "" },
                  { id: "moonshot", name: "月之暗面 Kimi", base_url: "" },
                  { id: "custom", name: "自定义中转站 (OpenAI 兼容)", base_url: "" },
                ]).map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>

            <div className={probeProvider === "custom" ? "sm:col-span-4" : "sm:col-span-6"}>
              <label className="block text-[11px] text-[var(--text-muted)] mb-1">
                API Key（留空则重新扫描当前已存 Key 的模型列表）
              </label>
              <input
                type="password"
                value={probeKey}
                onChange={(e) => setProbeKey(e.target.value)}
                placeholder="例如 DeepSeek sk-... / Gemini AIza... / OpenRouter sk-or-..."
                className="w-full rounded-lg px-3 py-2 bg-[var(--bg-card)] border border-[var(--border-card)]"
              />
            </div>

            {probeProvider === "custom" && (
              <div className="sm:col-span-3">
                <label className="block text-[11px] text-[var(--text-muted)] mb-1">自定义 Base URL</label>
                <input
                  type="text"
                  value={probeBaseUrl}
                  onChange={(e) => setProbeBaseUrl(e.target.value)}
                  placeholder="https://xxx/v1"
                  className="w-full rounded-lg px-2.5 py-2 bg-[var(--bg-card)] border border-[var(--border-card)]"
                />
              </div>
            )}

            <div className={probeProvider === "custom" ? "sm:col-span-2 flex items-end" : "sm:col-span-3 flex items-end"}>
              <button
                type="button"
                disabled={busy}
                onClick={handleProbeKey}
                className="w-full py-2 px-3 rounded-lg bg-teal-600 hover:bg-teal-500 text-white font-semibold inline-flex items-center justify-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${busy ? "animate-spin" : ""}`} />
                {busy ? "探测中…" : "识别并拉取模型"}
              </button>
            </div>
          </div>
          <div className="text-[11px] text-[var(--text-muted)]">
            Key 仅保存在本机 <code>.env</code>（已加入 .gitignore，绝不上传 GitHub）。识别成功后会自动拉回该 Key 可用的全部模型及对应推理强度。
          </div>
        </div>
      )}

      {/* Paused / Billing Warning */}
      {ai?.paused_reason && (
        <div className="p-3 rounded-xl bg-amber-500/15 border border-amber-500/35 text-amber-300 text-xs flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
          <div>
            <strong>定时复盘已自动暂停保护：</strong>
            {ai.paused_reason}
          </div>
        </div>
      )}

      {tip && (
        <div
          className={`p-2.5 rounded-lg text-xs ${
            tip.kind === "ok" ? "bg-emerald-500/15 text-emerald-400" : "bg-rose-500/15 text-rose-400"
          }`}
        >
          {tip.text}
        </div>
      )}

      {/* 4 Quota & Token Telemetry Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 tabular-nums">
        <div className="subtle-box p-3">
          <div className="text-[11px] text-[var(--text-muted)]">今日复盘统计</div>
          <div className="text-lg font-bold mt-1">
            {q?.today_calls ?? 0}{" "}
            <span className="text-sm font-normal text-[var(--text-muted)]">
              {(q?.daily_limit ?? dailyLimit) > 0 ? `/ 定时 ${q?.daily_limit ?? dailyLimit} 次` : "次 · 不限次"}
            </span>
          </div>
          <div className="text-[11px] text-[var(--text-secondary)] mt-0.5">
            手动随时可用 · 今日 {(q?.today_tokens ?? 0).toLocaleString()} Tokens
          </div>
        </div>

        <div className="subtle-box p-3">
          <div className="text-[11px] text-[var(--text-muted)]">累计调用次数</div>
          <div className="text-lg font-bold mt-1">{q?.total_calls ?? 0} 次</div>
          <div className="text-[11px] text-[var(--text-secondary)] mt-0.5">
            成功 {q?.success_calls ?? 0} 次 · 已探测 {ai?.models.length || 0} 个模型
          </div>
        </div>

        <div className="subtle-box p-3">
          <div className="text-[11px] text-[var(--text-muted)]">累计 Token 消耗统计</div>
          <div className="text-lg font-bold mt-1 text-violet-400">{(q?.total_tokens ?? 0).toLocaleString()}</div>
          <div className="text-[11px] text-[var(--text-secondary)] mt-0.5">
            输入 {(q?.total_input_tokens ?? 0).toLocaleString()} / 输出 {(q?.total_output_tokens ?? 0).toLocaleString()}（思考{" "}
            {(q?.total_reasoning_tokens ?? 0).toLocaleString()}）
          </div>
        </div>

        <div className="subtle-box p-3">
          <div className="text-[11px] text-[var(--text-muted)]">下次复盘时间 / 倒计时</div>
          <div className="text-sm font-bold mt-1.5 truncate">{ai?.next_review_bj || "—"}</div>
          <div className="text-[11px] text-[var(--text-secondary)] mt-0.5 truncate">
            {ai?.countdown_text || `上次复盘：${ai?.last_review_bj || "—"}`}
          </div>
        </div>
      </div>

      {/* Dynamic Model, Capability-Aware Reasoning Strength & Schedule Bar */}
      <div className="subtle-box p-3 flex flex-wrap items-end gap-3 text-xs">
        <div className="min-w-[200px]">
          <label className="block text-[11px] text-[var(--text-muted)] mb-1">
            该 Key 可用模型（共 {ai?.models.length || 0} 个）
          </label>
          <select
            value={model}
            onChange={(e) => handleModelChange(e.target.value)}
            className="w-full rounded-lg px-2.5 py-1.5 bg-[var(--bg-card)] border border-[var(--border-card)]"
          >
            {(ai?.models || []).map((m) => (
              <option key={m.id} value={m.id}>
                {m.id} [{m.badge}]
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="block text-[11px] text-[var(--text-muted)] mb-1">推理强度（按模型自动适配）</label>
          {selectedModelCap?.reasoning_mode === "effort" ? (
            <select
              value={effort}
              onChange={(e) => setEffort(e.target.value)}
              className="rounded-lg px-2.5 py-1.5 bg-[var(--bg-card)] border border-[var(--border-card)]"
            >
              <option value="high">高强度 (high · 推荐)</option>
              <option value="medium">中强度 (medium)</option>
              <option value="low">低强度 (low)</option>
            </select>
          ) : selectedModelCap?.reasoning_mode === "fixed_reasoning" ? (
            <div className="px-2.5 py-1.5 rounded-lg bg-violet-500/15 text-violet-300 border border-violet-500/30 font-medium">
              原生满血深度思考（自动开启）
            </div>
          ) : (
            <div className="px-2.5 py-1.5 rounded-lg bg-[var(--bg-card)] text-[var(--text-secondary)] border border-[var(--border-card)]">
              标准快速模式（无需调节强度）
            </div>
          )}
        </div>

        <div>
          <label className="block text-[11px] text-[var(--text-muted)] mb-1">定时复盘间隔</label>
          <select
            value={intervalHours}
            onChange={(e) => setIntervalHours(Number(e.target.value))}
            className="rounded-lg px-2.5 py-1.5 bg-[var(--bg-card)] border border-[var(--border-card)]"
          >
            <option value={4}>每 4 小时 1 次</option>
            <option value={6}>每 6 小时 1 次（推荐）</option>
            <option value={12}>每 12 小时 1 次</option>
            <option value={24}>每 24 小时 1 次</option>
          </select>
        </div>

        <div>
          <label className="block text-[11px] text-[var(--text-muted)] mb-1">定时每日上限（0=不限）</label>
          <input
            type="number"
            min={0}
            max={99}
            value={dailyLimit}
            onChange={(e) => setDailyLimit(Number(e.target.value))}
            className="w-24 rounded-lg px-2.5 py-1.5 bg-[var(--bg-card)] border border-[var(--border-card)] tabular-nums"
          />
        </div>

        <label className="inline-flex items-center gap-1.5 pb-1.5 cursor-pointer">
          <input type="checkbox" checked={autoApply} onChange={(e) => setAutoApply(e.target.checked)} />
          <span>每次复盘自动优化生效</span>
        </label>

        <button
          type="button"
          disabled={busy}
          onClick={() => handleSaveCfg()}
          className="ml-auto px-3.5 py-1.5 rounded-lg bg-teal-600 hover:bg-teal-500 text-white font-medium inline-flex items-center gap-1 cursor-pointer disabled:opacity-50"
        >
          <Save className="w-3.5 h-3.5" />
          保存设置
        </button>
      </div>

      {/* Review Logs */}
      {ai && ai.logs.length > 0 && (
        <div className="space-y-2">
          <div className="text-xs font-semibold text-[var(--text-secondary)]">最近 AI 复盘与 Token 消耗明细</div>
          <div className="space-y-2 max-h-[240px] overflow-y-auto">
            {ai.logs.map((log) => (
              <div key={log.id} className="subtle-box p-3 text-xs space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold">{log.time_bj}</span>
                    <span className="px-2 py-0.5 rounded bg-[var(--bg-card)] text-[11px]">{log.trigger_kind}</span>
                    <span className="text-[11px] text-violet-400">
                      {log.model} ({log.reasoning_effort})
                    </span>
                    {log.status === "success" ? (
                      <>
                        <span
                          className={`px-2 py-0.5 rounded text-[11px] ${
                            log.applied ? "bg-emerald-500/15 text-emerald-400" : "bg-slate-500/20 text-[var(--text-secondary)]"
                          }`}
                        >
                          {log.applied ? "已自动优化生效" : "未自动应用"}
                        </span>
                        {!log.applied && log.has_suggestion && (
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => handleApplyLog(log.id)}
                            className="px-2 py-0.5 rounded text-[11px] bg-teal-600/20 text-teal-400 hover:bg-teal-600/35 border border-teal-500/30 cursor-pointer disabled:opacity-50"
                          >
                            手动应用此方案
                          </button>
                        )}
                      </>
                    ) : (
                      <span className="px-2 py-0.5 rounded text-[11px] bg-rose-500/15 text-rose-400">调用未完成</span>
                    )}
                  </div>
                  <span className="tabular-nums text-[11px] text-[var(--text-muted)]">
                    消耗 {log.total_tokens.toLocaleString()} Tokens（思考 {log.reasoning_tokens.toLocaleString()}）
                  </span>
                </div>
                {log.status === "success" ? (
                  <>
                    <div className="text-[var(--text-primary)]">{log.diagnosis}</div>
                    <div className="text-[var(--text-secondary)]">
                      调整说明：{log.changes_summary} · 原回测 [{log.old_score_text}] → 新回测 [{log.new_score_text}]
                    </div>
                  </>
                ) : (
                  <div className="text-rose-400">{log.error_msg}</div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
