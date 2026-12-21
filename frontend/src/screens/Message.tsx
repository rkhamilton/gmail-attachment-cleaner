import type { ReactNode } from "react";

/** A page with only a title and an explanation. */
export function Message({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <main>
      <h1>{title}</h1>
      <p>{children}</p>
    </main>
  );
}
