import { useAppState } from "./api/client";
import { Browse } from "./browse/Browse";
import { Header } from "./components/Header";
import { CantOpen } from "./screens/CantOpen";
import { Message } from "./screens/Message";
import { Scanning } from "./screens/Scanning";
import { Setup } from "./screens/Setup";
import { SignIn } from "./screens/SignIn";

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
  if (state.view === "browse") return <Browse state={state} />;
  return (
    <>
      <Header state={state} />
      <main className="page">
        {state.view === "setup" && <Setup state={state} />}
        {state.view === "sign_in" && <SignIn state={state} />}
        {state.view === "opening" && (
          <p role="status">Opening {state.account}…</p>
        )}
        {state.view === "closing" && (
          <p role="status">Signing out of {state.account}…</p>
        )}
        {state.view === "cant_open" && <CantOpen account={state.account!} />}
        {state.view === "scanning" && <Scanning progress={state.scan} />}
      </main>
    </>
  );
}
