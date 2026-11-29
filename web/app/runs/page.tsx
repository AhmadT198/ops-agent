import { RunsView } from "@/components/RunsView";
import { pageMeta } from "@/lib/meta";

export const metadata = pageMeta("Runs & trace", "Every tool call, model decision and human approval behind a run, in order.");

export default function Page() {
  return <RunsView />;
}
