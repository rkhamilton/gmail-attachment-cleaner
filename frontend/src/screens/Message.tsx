import type { ReactNode } from "react";
import { Header } from "../components/Header";

/** A page with only a title and an explanation. */
export function Message({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <>
      <Header account={null} />
      <main className="page">
        <h1>{title}</h1>
        <p>{children}</p>
      </main>
    </>
  );
}
