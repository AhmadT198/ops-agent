import { OutboxView } from "@/components/OutboxView";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta("Outbox", "Every approved email, and proof that each one went out exactly once, even after a crash.");

export default function Page() {
  return <OutboxView />;
}
