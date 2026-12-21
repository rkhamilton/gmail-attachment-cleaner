import { useState } from "react";
import { Button, FileTrigger, Link } from "react-aria-components";
import {
  type AppState,
  type KeyProblem,
  addKey,
  retrySignIn,
  signInAddress,
} from "../api/client";

const keyProblems: Record<KeyProblem, string> = {
  not_a_key:
    "This isn't the file from Google. Look for a file whose name starts with client_secret and ends with .json.",
  wrong_kind:
    "This key is for a different kind of app. On Google's setup page, choose Desktop app, then download the file again.",
};

const gmailApiPage =
  "https://console.cloud.google.com/apis/library/gmail.googleapis.com";

export function Setup({ state }: { state: AppState }) {
  return (
    <>
      <h1>Set up Gmail Attachment Cleaner</h1>
      <p>
        This app lets you free up Google storage by removing or shrinking email
        attachments that you select. It runs only on this computer. Nothing in
        your Gmail changes until you choose to.
      </p>
      <ol className="steps">
        <KeyStep done={state.key_added} />
        <SignInStep active={state.key_added} problem={state.sign_in_problem} />
        <li className="step upcoming">
          <h2>Find your emails with attachments</h2>
          <p>This starts on its own after you sign in.</p>
        </li>
      </ol>
    </>
  );
}

function KeyStep({ done }: { done: boolean }) {
  const [problem, setProblem] = useState<KeyProblem | null>(null);

  async function choose(files: FileList | null) {
    const file = files?.[0];
    if (file) setProblem(await addKey(file));
  }

  return (
    <li className={done ? "step done" : "step"}>
      <h2>
        Add your Google key{" "}
        {done && <span className="tick" aria-label="done" role="img" />}
      </h2>
      {done ? (
        <p>
          Your key is added.{" "}
          <FileTrigger
            acceptedFileTypes={[".json", "application/json"]}
            onSelect={choose}
          >
            <Button className="link-button">Choose a different file</Button>
          </FileTrigger>
        </p>
      ) : (
        <>
          <p>
            Choose the file you downloaded from Google during setup. Its name
            starts with <code>client_secret</code> and ends with{" "}
            <code>.json</code>.
          </p>
          <FileTrigger
            acceptedFileTypes={[".json", "application/json"]}
            onSelect={choose}
          >
            <Button className="primary">Choose file</Button>
          </FileTrigger>
          <p className="hint">
            Don't have it yet? Follow the steps under "Connect the app to your
            Gmail" in the app's README file.
          </p>
        </>
      )}
      {problem && (
        <p className="problem" role="alert">
          {keyProblems[problem]}
        </p>
      )}
    </li>
  );
}

function SignInStep({
  active,
  problem,
}: {
  active: boolean;
  problem: AppState["sign_in_problem"];
}) {
  return (
    <li className={active ? "step" : "step upcoming"}>
      <h2>Sign in to Google</h2>
      {active && (
        <>
          <p>
            Sign in with the Gmail account you want to clean up. It must be the
            account you used to create the key.
          </p>
          <p>
            Google will ask to let this app read, change and delete your email.
            The app needs this to clean up attachments later. Allow all of it.
          </p>
          {problem === "api_not_enabled" ? (
            <ApiNotEnabled />
          ) : (
            <>
              {problem && (
                <p className="problem" role="alert">
                  {problem === "cancelled"
                    ? "Google didn't finish signing you in. Check that you're signing in with the account you used to create the key, then try again."
                    : "The app wasn't given full access to your email. Sign in again and allow everything Google asks for."}
                </p>
              )}
              <Link className="primary button" href={signInAddress}>
                Sign in with Google
              </Link>
            </>
          )}
        </>
      )}
    </li>
  );
}

function ApiNotEnabled() {
  return (
    <div className="problem" role="alert">
      <p>
        Gmail access isn't turned on for your key yet. Open the Gmail API page,
        check that your project is selected at the top, and click{" "}
        <strong>Enable</strong>. It can take a few minutes to start working.
      </p>
      <div className="actions">
        <Link
          className="button"
          href={gmailApiPage}
          target="_blank"
          rel="noreferrer"
        >
          Open the Gmail API page
        </Link>
        <Button className="primary" onPress={retrySignIn}>
          Try again
        </Button>
      </div>
    </div>
  );
}
