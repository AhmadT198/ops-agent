import type { ReactNode } from "react";

/** A page's title on its own pane, because text can't sit on the dates behind it. */
export function PageHead({ title, children, aside }: { title: string; children?: ReactNode; aside?: ReactNode }) {
  return (
    <div className="card px-6 py-6 sm:px-8 sm:py-7 flex flex-wrap items-end gap-x-6 gap-y-4">
      <div className="flex-1 min-w-60">
        <h1 className="title">{title}</h1>
        {children && <div className="text-lg text-muted mt-3 max-w-2xl">{children}</div>}
      </div>
      {aside}
    </div>
  );
}
