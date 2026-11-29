import { AdminView } from "@/components/AdminView";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta("Ops lead", "Connect a tracker and Gmail, set the daily run, and decide real drafts. Ops leads only.");

export default function Page() {
  return <AdminView />;
}
