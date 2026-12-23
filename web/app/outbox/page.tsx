import { OutboxView } from "@/components/OutboxView";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta("Outbox", "Every approved email. None is ever sent twice, even after a crash.");

export default function Page() {
  return <OutboxView />;
}
