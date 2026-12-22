import type { ReactNode } from "react";
import type { AppState } from "../api/client";
import { AccountMenu } from "./AccountMenu";
import { Icon } from "./Icon";

/** The top of every page: the app's name, the steps, help and the account. */
export function Header({
  state,
  children,
  help,
}: {
  state?: AppState; // none when the app can't be reached
  children?: ReactNode;
  help?: ReactNode;
}) {
  return (
    <header className="top">
      <span className="app-name">
        <span className="app-mark">
          <Icon name="attachment" />
        </span>
        Gmail Attachment Cleaner
      </span>
      {children}
      <span className="top-end">
        {help}
        {state?.account && (
          <AccountMenu account={state.account} state={state} />
        )}
      </span>
    </header>
  );
}
