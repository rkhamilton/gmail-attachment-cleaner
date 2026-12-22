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

const googleSetupPage =
  "https://console.cloud.google.com/auth/overview/personal";
const gmailApiPage =
  "https://console.cloud.google.com/apis/library/gmail.googleapis.com";

export function Setup({ state }: { state: AppState }) {
  return (
    <>
      <h1>Set up Gmail Attachment Cleaner</h1>
      <p>
        Free up Google storage by removing or downsizing the attachments in
        emails you choose. The emails are kept. The app runs only on this
        computer, and nothing in Gmail changes until you clean the emails you
        chose.
      </p>
      <ol className="setup-steps">
        <KeyStep done={state.key_added} />
        <SignInStep active={state.key_added} problem={state.sign_in_problem} />
        <li className="setup-step upcoming">
          <h2>Find your emails with attachments</h2>
          <p>This starts automatically after you sign in.</p>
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
    <li className={done ? "setup-step done" : "setup-step"}>
      <h2>Add your Google key</h2>
      {done ? (
        <p>
          Your key is added.{" "}
          <FileTrigger
            acceptedFileTypes={[".json", "application/json"]}
            onSelect={choose}
          >
            <Button className="link">Choose a different file</Button>
          </FileTrigger>
        </p>
      ) : (
        <>
          <p>
            The app needs its own key to your Gmail. You create it once, it's
            free, and it works only for your account.
          </p>
          <GetKey />
          <p>
            Then choose the file you downloaded. Its name starts with{" "}
            <code>client_secret</code> and ends with <code>.json</code>.
          </p>
          <FileTrigger
            acceptedFileTypes={[".json", "application/json"]}
            onSelect={choose}
          >
            <Button className="primary">Choose file</Button>
          </FileTrigger>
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

/** The same steps as in README.md. */
function GetKey() {
  return (
    <ol className="key-steps">
      <li>
        Open{" "}
        <Link
          className="link"
          href={googleSetupPage}
          target="_blank"
          rel="noreferrer"
        >
          Google's setup page
        </Link>
        , signed in with <strong>the Gmail account you want to clean up</strong>
        . If you have several accounts, check the picture in the top right
        corner.
      </li>
      <li>
        For the application type, choose <strong>Desktop app</strong>. Accept
        the terms and click <strong>Continue</strong>.
      </li>
      <li>
        Click <strong>Download JSON</strong>. Google shows this only once. Keep
        the file private.
      </li>
      <li>
        Open the{" "}
        <Link
          className="link"
          href={gmailApiPage}
          target="_blank"
          rel="noreferrer"
        >
          Gmail API page
        </Link>
        , check that the project named at the top is the one you just created,
        and click <strong>Enable</strong>.
      </li>
    </ol>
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
    <li className={active ? "setup-step" : "setup-step upcoming"}>
      <h2>Sign in to Google</h2>
      {active && (
        <>
          <p>
            Sign in with the Gmail account you want to clean up. It must be the
            account you used to create the key.
          </p>
          <p>
            Google will ask to let this app read, change and delete your email.
            The app needs this to remove files from emails later. Allow all of
            it.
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
      <div className="problem-actions">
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
