import { diffWords } from "diff";

/** Word-level tracked changes: insertions underlined in accent, deletions struck through. */
export function DiffView({ before, after }: { before: string; after: string }) {
  const parts = diffWords(before, after);
  return (
    <p className="whitespace-pre-wrap [overflow-wrap:anywhere] text-[15px] leading-relaxed" data-testid="diff">
      {parts.map((p, i) =>
        p.added ? (
          <ins key={i} className="diff-add">{p.value}</ins>
        ) : p.removed ? (
          <del key={i} className="diff-del">{p.value}</del>
        ) : (
          <span key={i}>{p.value}</span>
        ),
      )}
    </p>
  );
}
