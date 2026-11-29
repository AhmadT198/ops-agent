import { ApprovalsView } from "@/components/ApprovalsView";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta("Approvals", "Read, edit, approve or reject each draft the agent wrote. Nothing is sent without your click.");

export default function Page() {
  return <ApprovalsView />;
}
