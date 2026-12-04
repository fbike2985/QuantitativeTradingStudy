import { useCallback, useEffect, useState } from "react";
import { Activity, KeyRound, LayoutDashboard, Moon, Sliders, Sun } from "lucide-react";
import { api, ConfigStatus, DashboardData, FlagshipSnapshot } from "./api";
import { ConnectModal } from "./components/ConnectModal";
import { OverviewView } from "./views/OverviewView";
import { StrategyView } from "./views/StrategyView";

type TabId = "overview" | "optimize";

export default function App() {
  const [dark, setDark] = useState(true);
  const [tab, setTab] = useState<TabId>("overview");
  const [data, setData] = useState<DashboardData | null>(null);
  const [loading, setLoading] = useState(false);
  const [livePrice, setLivePrice] = useState<number | null>(null);
  const [connectOpen, setConnectOpen] = useState(false);

  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark);
  }, [dark]);

  const loadDashboard = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.getDashboard();
      setData(res);
    } catch {
      // ignore transient error
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDashboard();
    const timer = setInterval(loadDashboard, 10000);

    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    let ws: WebSocket | null = null;
    let closed = false;
    const connectWs = () => {
      if (closed) return;
      ws = new WebSocket(`${proto}://${window.location.host}/ws/quote`);
      ws.onmessage = (evt) => {
        try {
          const msg = JSON.parse(evt.data);
          if (typeof msg.price === "number") {
            setLivePrice(msg.price);
          }
        } catch {
          // ignore
        }
      };
      ws.onclose = () => {
        if (!closed) setTimeout(connectWs, 3000);
      };
    };
    connectWs();

    return () => {
      closed = true;
      clearInterval(timer);
      ws?.close();
    };
  }, [loadDashboard]);

  const handleFlagshipUpdated = (next: FlagshipSnapshot) => {
    setData((prev) => (prev ? { ...prev, flagship: next } : prev));
  };

  const handleConfigUpdated = (_next: ConfigStatus) => {
    loadDashboard();
  };

  return (
    <div className="min-h-screen flex flex-col">
      <header className="sticky top-0 z-30 border-b border-[var(--border-card)] bg-[var(--bg-card)]/90 backdrop-blur-md">
        <div className="max-w-6xl mx-auto px-4 h-14 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="w-8 h-8 rounded-lg bg-teal-600 text-white flex items-center justify-center font-bold text-sm">
              短
            </div>
            <span className="font-bold text-base tracking-tight">OKX 极简短线模拟盘</span>
            <span className="text-[11px] font-semibold px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-400 border border-amber-500/30">
              模拟盘
            </span>
            {data?.fx && (
              <span className="hidden sm:inline-block text-xs text-[var(--text-muted)] tabular-nums ml-1">
                1 USD ≈ ¥{data.fx.rate.toFixed(2)}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            {data?.flagship.active && (
              <span className="hidden sm:inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs bg-emerald-500/15 text-emerald-400 border border-emerald-500/30">
                <Activity className="w-3.5 h-3.5 animate-pulse" />
                自动交易中
              </span>
            )}
            <button
              onClick={() => setConnectOpen(true)}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border cursor-pointer ${
                data?.config_status.configured
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                  : "border-teal-500 bg-teal-600 text-white"
              }`}
            >
              <KeyRound className="w-3.5 h-3.5" />
              {data?.config_status.configured ? "已连模拟盘" : "连接模拟盘"}
            </button>
            <button
              onClick={() => setDark((d) => !d)}
              title="切换浅色/深色主题"
              className="p-2 rounded-lg border border-[var(--border-card)] hover:bg-[var(--bg-subtle)] cursor-pointer"
            >
              {dark ? <Sun className="w-4 h-4 text-amber-400" /> : <Moon className="w-4 h-4 text-slate-600" />}
            </button>
          </div>
        </div>

        {/* Ultra-clean 2-tab bar */}
        <div className="max-w-6xl mx-auto px-4 flex items-center gap-2">
          <button
            onClick={() => setTab("overview")}
            className={`inline-flex items-center gap-1.5 px-4 py-2.5 text-sm font-semibold border-b-2 cursor-pointer ${
              tab === "overview"
                ? "border-teal-400 text-teal-400"
                : "border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            }`}
          >
            <LayoutDashboard className="w-4 h-4" />
            我的模拟盘
          </button>
          <button
            onClick={() => setTab("optimize")}
            className={`inline-flex items-center gap-1.5 px-4 py-2.5 text-sm font-semibold border-b-2 cursor-pointer ${
              tab === "optimize"
                ? "border-teal-400 text-teal-400"
                : "border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
            }`}
          >
            <Sliders className="w-4 h-4" />
            优化策略与回测
          </button>
        </div>
      </header>

      <main className="flex-1 max-w-6xl w-full mx-auto px-4 py-5">
        {tab === "overview" ? (
          <OverviewView
            dark={dark}
            data={data}
            livePrice={livePrice}
            loading={loading}
            onRefresh={loadDashboard}
            onFlagshipUpdated={handleFlagshipUpdated}
            onOpenConnect={() => setConnectOpen(true)}
            onGoOptimize={() => setTab("optimize")}
          />
        ) : (
          <StrategyView
            dark={dark}
            data={data}
            onFlagshipUpdated={handleFlagshipUpdated}
            onRefreshDashboard={loadDashboard}
          />
        )}
      </main>

      <ConnectModal
        open={connectOpen}
        status={data?.config_status || null}
        onClose={() => setConnectOpen(false)}
        onUpdated={handleConfigUpdated}
      />
    </div>
  );
}
