import { useState } from "react";
import { Button, FileTrigger, Link } from "react-aria-components";
import {
  type AppState,
  type KeyProblem,
  addKey,
  cancelAdding,
} from "../api/client";
import { SignInWithGoogle, gmailApiPage } from "./SignInWithGoogle";

const keyProblems: Record<KeyProblem, string> = {
  not_a_key:
    "This isn't the file from Google. Look for a file whose name starts with client_secret and ends with .json.",
  wrong_kind:
    "This key is for a different kind of app. On Google's setup page, choose Desktop app, then download the file again.",
};

const googleSetupPage =
  "https://console.cloud.google.com/auth/overview/personal";

export function Setup({ state }: { state: AppState }) {
  const another = state.accounts.length > 0;
  return (
    <>
      {another ? (
        <>
          <h1>Add another account</h1>
          <p>
            Each account needs its own Google key. Its emails, choices and
            history are kept separate from your other accounts.
          </p>
          <Button onPress={() => void cancelAdding().catch(() => {})}>
            Cancel
          </Button>
        </>
      ) : (
        <>
          <h1>Set up Gmail Attachment Cleaner</h1>
          <p>
            Free up Google storage by removing or downsizing the attachments in
            emails you choose. The emails are kept. The app runs only on this
            computer, and nothing in Gmail changes until you clean the emails
            you chose.
          </p>
        </>
      )}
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
        Keep <strong>Create a new project</strong>. For the application type,
        choose <strong>Desktop app</strong>. For the name, enter anything you'll
        recognize, such as <code>attachment-cleaner-app</code>.
      </li>
      <li>
        Leave <strong>Use this client for an AI-powered agent</strong>{" "}
        unchecked. Agree to Google's policy and click <strong>Continue</strong>.
      </li>
      <li>
        When Google shows <strong>OAuth client created</strong>, click{" "}
        <strong>Download JSON</strong>. Google shows this only once. Keep the
        file private.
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
          <SignInWithGoogle problem={problem} />
        </>
      )}
    </li>
  );
}
