import { useState } from "react";
import { useMay } from "../App";
import { ApiError, type Delivery, type Draft, type SlackBlock, get, post } from "../api";
import { Button, Problem, useAction, useLoad, when } from "../ui";

/** Word a message about an approved decision, show it exactly as stored, and send it only when a person says so. */
export function SlackMessage({ reviewId }: { reviewId: string }) {
  const may = useMay();
  const { busy, error, run } = useAction();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [delivery, setDelivery] = useState<Delivery | null>(null);
  const [asking, setAsking] = useState(false);
  const slack = useLoad<{ configured: boolean }>(draft && may("comms:send") ? "/deliveries/slack" : null);
  if (!draft) {
    const make = async () => {
      const made = await post<Draft>(`/reviews/${reviewId}/slack-message`);
      if (may("comms:send")) setDelivery(await get<Delivery | null>(`/drafts/${made.draft_id}/delivery`));
      setDraft(made);
    };
    return <><Button quiet disabled={busy} onClick={() => run(make)}>Draft a Slack message</Button><Problem error={error} /></>;
  }
  const unknown = delivery?.state === "UNKNOWN";
  const send = () => run(async () => {
    setAsking(false);
    const url = `/drafts/${draft.draft_id}/delivery`;
    try {
      setDelivery(await post<Delivery>(url, { again: unknown }));
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) setDelivery(await get<Delivery | null>(url)); // someone else was faster
      throw e;
    }
  });
  const { blocks } = (draft.draft as { message: { blocks: SlackBlock[] } }).message;
  return (
    <section aria-label="Slack message" className="space-y-3 rounded-lg border border-line p-4 text-sm">
      {!delivery && <p className="font-semibold text-warn">Not sent yet. Check the text first.</p>}
      <div className="space-y-2">{blocks.map((b, n) => <Block key={n} block={b} />)}</div>
      {delivery?.state === "SENT" && <p role="status" className="font-semibold text-good">✓ Sent to Slack {when(delivery.started_at)}</p>}
      {delivery?.state === "SENDING" && <p role="status">Being sent…</p>}
      {delivery?.state === "FAILED" && <p role="status" className="font-semibold text-bad">Not sent. {delivery.error}</p>}
      {unknown && <p role="status" className="font-semibold text-warn">It is not known whether this arrived. Look in the channel before you send it again.</p>}
      {slack.data && !slack.data.configured && <p className="text-muted">Slack is not set up, so this can only be copied. See SLACK_WEBHOOK_URL in .env.example.</p>}
      {slack.data?.configured && delivery?.state !== "SENT" && delivery?.state !== "SENDING" && (asking ? (
        <div className="flex flex-wrap items-center gap-3">
          <p className="font-medium">Send this text to the Slack channel now? It cannot be taken back from here.</p>
          <Button disabled={busy} onClick={send}>Yes, send it</Button><Button quiet onClick={() => setAsking(false)}>Cancel</Button>
        </div>
      ) : <Button disabled={busy} onClick={() => setAsking(true)}>{delivery ? "Send again" : "Send to Slack"}</Button>)}
      <Problem error={error} />
    </section>
  );
}

const plain = (text: string) => text.replace(/<([^|>]+)\|([^>]+)>/g, "$2 ($1)").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&");

function Block({ block: b }: { block: SlackBlock }) {
  const text = b.text?.text ?? b.elements?.map((e) => e.text).join(" ") ?? "";
  if (b.type === "header") return <p className="text-base font-semibold">{text}</p>;
  if (b.type === "context") return <p className="text-muted">{text}</p>;
  const title = /^\*([^*\n]+)\*\n/.exec(text);
  return <div>{title && <p className="font-semibold">{title[1]}</p>}<p className="whitespace-pre-line">{plain(title ? text.slice(title[0].length) : text)}</p></div>;
}
