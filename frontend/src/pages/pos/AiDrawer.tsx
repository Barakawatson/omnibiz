import { useLiveQuery } from "dexie-react-hooks";
import { useState } from "react";
import type { components } from "../../api-types";
import { apiError, client } from "../../lib/api";
import { db } from "../../lib/db";
import { parse } from "../../lib/money";

type Reply = components["schemas"]["AiReply"];
interface Msg { from: "me" | "ai"; text: string; proposals?: number[]; tools?: string[] }

export function AiDrawer({ online, onClose }: { online: boolean; onClose: () => void }) {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [text, setText] = useState("");
  const [convo, setConvo] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [decided, setDecided] = useState<Record<number, string>>({});

  // Works offline: computed from the local store, so the till is never blank.
  const lowStock = useLiveQuery(async () => {
    const [variants, stock] = await Promise.all([db.variants.toArray(), db.stock.toArray()]);
    const onHand = new Map<number, bigint>();
    for (const s of stock) onHand.set(s.variantId, (onHand.get(s.variantId) ?? 0n) + parse(s.onHand));
    return variants.filter((v) => parse(v.reorder_level) > 0n && (onHand.get(v.id) ?? 0n) <= parse(v.reorder_level)).slice(0, 5);
  }, [], []);

  async function send(e: React.SyntheticEvent) {
    e.preventDefault();
    const q = text.trim();
    if (!q || busy) return;
    setText("");
    setMsgs((m) => [...m, { from: "me", text: q }]);
    setBusy(true);
    const { data, error } = await client.POST("/api/v1/ai/messages", { body: { text: q, conversation_id: convo, surface: "POS" } });
    setBusy(false);
    if (!data) return setMsgs((m) => [...m, { from: "ai", text: apiError(error) }]);
    const r: Reply = data;
    setConvo(r.conversation_id);
    setMsgs((m) => [...m, { from: "ai", text: r.text || "(no answer)", proposals: r.proposals, tools: r.tools }]);
  }

  async function decide(id: number, verb: "approve" | "reject") {
    const { data, error } = await client.POST(`/api/v1/ai/proposals/{proposal_id}/${verb}`, { params: { path: { proposal_id: id } } });
    setDecided((d) => ({ ...d, [id]: data ? data.status : apiError(error) }));
  }

  return (
    <aside className="fixed inset-y-0 right-0 z-20 flex w-96 max-w-full flex-col border-l bg-white shadow-xl" aria-label="AI Store Manager">
      <header className="flex items-center justify-between border-b p-3">
        <h2 className="font-semibold">AI Store Manager</h2>
        <button onClick={onClose} aria-label="Close" className="px-2 text-xl">×</button>
      </header>
      <div className="flex-1 space-y-3 overflow-y-auto p-3 text-sm">
        {lowStock && lowStock.length > 0 && (
          <div className="rounded bg-amber-50 p-2">
            <b>Low stock right now</b>
            <ul className="list-disc pl-5">{lowStock.map((v) => <li key={v.id}>{v.name}</li>)}</ul>
          </div>
        )}
        {!online && <p className="rounded bg-slate-100 p-2">The assistant needs a connection. Everything above still works offline.</p>}
        {msgs.map((m, i) => (
          <div key={i} className={m.from === "me" ? "text-right" : ""}>
            <p className={`inline-block max-w-[90%] whitespace-pre-wrap rounded p-2 text-left ${m.from === "me" ? "bg-teal-700 text-white" : "bg-slate-100"}`}>{m.text}</p>
            {m.proposals?.map((id) => (
              <div key={id} className="mt-1 rounded border p-2 text-left">
                Proposal #{id} is waiting for your approval. Nothing changes until you approve.
                {decided[id] ? <b className="ml-2">{decided[id]}</b> : (
                  <span className="ml-2 space-x-2">
                    <button className="rounded bg-teal-700 px-2 py-0.5 text-white" onClick={() => decide(id, "approve")}>Approve</button>
                    <button className="rounded border px-2 py-0.5" onClick={() => decide(id, "reject")}>Reject</button>
                  </span>
                )}
              </div>
            ))}
          </div>
        ))}
        {busy && <p className="text-slate-500">Thinking...</p>}
      </div>
      <form onSubmit={send} className="flex gap-2 border-t p-3">
        <input value={text} onChange={(e) => setText(e.target.value)} disabled={!online} placeholder="What were my top 5 profit items this week?"
          className="flex-1 rounded border px-2 py-1" aria-label="Ask the AI Store Manager" />
        <button disabled={!online || busy} className="rounded bg-teal-700 px-3 text-white disabled:opacity-50">Ask</button>
      </form>
    </aside>
  );
}
