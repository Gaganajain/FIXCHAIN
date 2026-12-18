import { AlertTriangle, CheckCircle2, Link2, Play, Repeat, RotateCcw, Smartphone, Speaker, Volume2, VolumeX, XCircle } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Btn, ErrorNote, Panel, Pill, Segmented, SimTag } from "../components/kit";
import { useV1, v1 } from "../lib/v1";

type Msg = { ts: number; side: "customer" | "soundbox"; en: string; hi: string; tone: string; speak: boolean };
type Txn = { txn_ref: string; bank_status: string; amount_paise: number; refund_status?: string; created_at: number };
type CounterState = { shop: string; txns: Txn[]; log: Msg[]; warned: boolean };

const toneCls: Record<string, string> = {
  ok: "border-good/30 bg-good/10",
  warn: "border-warn/40 bg-warn/10",
  info: "border-line bg-raised",
};

function Bubble({ m, lang }: { m: Msg; lang: "hi" | "en" }) {
  const Icon = m.tone === "ok" ? CheckCircle2 : m.tone === "warn" ? AlertTriangle : Link2;
  return (
    <div className={`rounded-xl border px-3 py-2 text-[13px] leading-snug ${toneCls[m.tone] ?? toneCls.info}`}>
      <div className="flex gap-2">
        <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${m.tone === "ok" ? "text-good" : m.tone === "warn" ? "text-warn" : "text-brand-2"}`} />
        <span>{lang === "hi" ? m.hi : m.en}</span>
      </div>
    </div>
  );
}

/** Two sides of one counter: the customer's phone and the shop's Soundbox see the same live truth. */
export function Counter() {
  const { data, error, reload } = useV1<CounterState>("/counter", 1000);
  const [lang, setLang] = useState<"hi" | "en">("hi");
  const [voice, setVoice] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const spoken = useRef<number>(-1);

  // Soundbox speaks each new announcement (browser speech, no API key needed)
  useEffect(() => {
    const log = data?.log ?? [];
    if (spoken.current === -1) { spoken.current = log.length; return; }
    const fresh = log.slice(spoken.current).filter((m) => m.side === "soundbox" && m.speak);
    spoken.current = log.length;
    if (!voice || !fresh.length || !("speechSynthesis" in window)) return;
    for (const m of fresh) {
      const u = new SpeechSynthesisUtterance(lang === "hi" ? m.hi : m.en);
      u.lang = lang === "hi" ? "hi-IN" : "en-IN";
      u.rate = 0.95;
      window.speechSynthesis.speak(u);
    }
  }, [data?.log, voice, lang]);

  const act = async (id: string, path: string, body: unknown = {}) => {
    setBusy(id); setErr(null);
    try { await v1(`/counter${path}`, { body }); await reload(); }
    catch (e) { setErr((e as Error).message); }
    finally { setBusy(null); }
  };

  // One click plays the whole story with pauses, so the presenter can just talk.
  const play = async () => {
    const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));
    setBusy("play"); setErr(null); spoken.current = -1;
    try {
      const steps: [string, unknown, number][] = [
        ["/reset", {}, 600], ["/pay", { amount_paise: 50000, pending: true }, 5000],
        ["/pay-again", {}, 5000], ["/pay-again", {}, 4500], ["/bank", { outcome: "SUCCESS" }, 0],
      ];
      for (const [path, body, pause] of steps) { await v1(`/counter${path}`, { body }); await reload(); await wait(pause); }
    } catch (e) { setErr((e as Error).message); }
    finally { setBusy(null); }
  };

  const log = data?.log ?? [];
  const cust = log.filter((m) => m.side === "customer");
  const box = log.filter((m) => m.side === "soundbox");
  const txns = data?.txns ?? [];
  const pending = txns.some((t) => t.bank_status === "PENDING");

  return (
    <div className="space-y-4">
      <section className="rounded-2xl bg-night p-4 text-white md:p-5">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[17px] font-bold">Bharosa · one payment, both sides of the counter</h2>
          <SimTag label="Simulated money" />
          <div className="ml-auto flex items-center gap-2">
            <Segmented dark value={lang} onChange={(v) => setLang(v as "hi" | "en")} options={[{ value: "hi", label: "हिन्दी" }, { value: "en", label: "English" }]} />
            <Btn variant="dark" size="sm" onClick={() => setVoice(!voice)} title="Soundbox voice">
              {voice ? <Volume2 className="h-4 w-4" /> : <VolumeX className="h-4 w-4" />}
            </Btn>
          </div>
        </div>
        <p className="mt-1.5 text-[12px] text-white/55">
          Never promises the shop money the bank hasn't confirmed. Warns before a double payment. Links a retry to the
          first payment and returns a rule-confirmed duplicate automatically.
        </p>
        <div className="mt-3 flex flex-wrap gap-2">
          <Btn variant="good" size="sm" busy={busy === "play"} disabled={!!busy} onClick={play}>
            <Play className="h-3.5 w-3.5" /> Play full demo
          </Btn>
          <Btn variant="dark" size="sm" busy={busy === "pay"} onClick={() => act("pay", "/pay", { amount_paise: 50000, pending: true })}>
            1 · Customer pays ₹500 (bank slow)
          </Btn>
          <Btn variant="dark" size="sm" busy={busy === "again"} disabled={!txns.length} onClick={() => act("again", "/pay-again", {})}>
            <Repeat className="h-3.5 w-3.5" /> 2 · Customer taps pay again
          </Btn>
          <Btn variant="dark" size="sm" busy={busy === "ok"} disabled={!pending} onClick={() => act("ok", "/bank", { outcome: "SUCCESS" })}>
            <CheckCircle2 className="h-3.5 w-3.5" /> 3a · Bank completes 1st
          </Btn>
          <Btn variant="dark" size="sm" busy={busy === "fail"} disabled={!pending} onClick={() => act("fail", "/bank", { outcome: "FAILED" })}>
            <XCircle className="h-3.5 w-3.5" /> 3b · Bank fails 1st
          </Btn>
          <Btn variant="dark" size="sm" busy={busy === "reset"} onClick={() => { spoken.current = -1; act("reset", "/reset", {}); }}>
            <RotateCcw className="h-3.5 w-3.5" /> Reset
          </Btn>
        </div>
        <ErrorNote error={err ?? error} />
      </section>

      <div className="grid gap-4 lg:grid-cols-[1fr_1fr_0.9fr]">
        <Panel title="Customer's phone" icon={<Smartphone className="h-4 w-4" />} subtitle="Paytm app · Priya">
          <div className="mx-auto max-w-sm space-y-2">
            {cust.length ? cust.map((m, i) => <Bubble key={i} m={m} lang={lang} />) : <p className="text-[12px] text-ink-3">Press ▶ Play full demo, or the numbered steps one by one.</p>}
          </div>
        </Panel>
        <Panel title="Shop's Soundbox" icon={<Speaker className="h-4 w-4" />} subtitle={data?.shop ?? "Ramesh Kirana Store"}>
          <div className="mx-auto max-w-sm space-y-2">
            {box.length ? box.map((m, i) => <Bubble key={i} m={m} lang={lang} />) : <p className="text-[12px] text-ink-3">Silent - nothing received yet.</p>}
          </div>
        </Panel>
        <Panel title="What Bharosa sees" icon={<Link2 className="h-4 w-4" />} subtitle="Linked payments · same payer, shop, amount">
          <div className="space-y-2">
            {txns.length ? txns.map((t, i) => (
              <div key={t.txn_ref} className="flex items-center justify-between gap-2 rounded-xl border border-line px-3 py-2 text-[12.5px]">
                <div>
                  <div className="font-mono text-[11.5px]">{i === 0 ? "1st" : "2nd"} · {t.txn_ref}</div>
                  <div className="text-ink-3">₹{(t.amount_paise / 100).toLocaleString("en-IN")}</div>
                </div>
                <div className="flex flex-col items-end gap-1">
                  <Pill tone={t.bank_status === "SUCCESS" ? "good" : t.bank_status === "PENDING" ? "warn" : "critical"} dot>{t.bank_status}</Pill>
                  {t.refund_status && <Pill tone="info">returned to customer</Pill>}
                </div>
              </div>
            )) : <p className="text-[12px] text-ink-3">No payments yet.</p>}
            {txns.length > 1 && <p className="text-[11.5px] text-ink-3">Linked as one sale with {txns.length} attempts.</p>}
          </div>
        </Panel>
      </div>
    </div>
  );
}
