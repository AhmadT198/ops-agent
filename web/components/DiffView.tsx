import { diffWords } from "diff";

/** Word-level tracked changes: insertions highlighted, deletions struck through. */
export function DiffView({ before, after }: { before: string; after: string }) {
  const parts = diffWords(before, after);
  return (
    <p className="whitespace-pre-wrap [overflow-wrap:anywhere] leading-relaxed" data-testid="diff">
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
