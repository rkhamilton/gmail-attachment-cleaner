import { useAppState } from "./api/client";
import { Header } from "./components/Header";
import { Finished } from "./screens/Finished";
import { Message } from "./screens/Message";
import { Scanning } from "./screens/Scanning";
import { Setup } from "./screens/Setup";
import { SignInAgain } from "./screens/SignInAgain";

export function App() {
  const connection = useAppState();

  switch (connection.status) {
    case "loading":
      return null;
    case "no_session":
      return (
        <Message title="Open the app with the start command">
          This page was opened without starting the app. Run the start command
          again, and the app opens in a new window.
        </Message>
      );
    case "stopped":
      return (
        <Message title="The app has stopped">
          Start it again with the start command. This page reconnects when it's
          running.
        </Message>
      );
  }

  const { state } = connection;
  const signedIn = state.view === "scanning" || state.view === "finished";
  return (
    <>
      {signedIn && state.account && <Header account={state.account} />}
      <main>
        {state.view === "setup" && <Setup state={state} />}
        {state.view === "sign_in_again" && (
          <SignInAgain account={state.account} />
        )}
        {state.view === "scanning" && <Scanning progress={state.scan} />}
        {state.view === "finished" && state.totals && (
          <Finished totals={state.totals} progress={state.scan} />
        )}
      </main>
    </>
  );
}
