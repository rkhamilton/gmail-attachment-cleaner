import { Button, Link } from "react-aria-components";
import {
  type AppState,
  INTERCEPTED,
  retrySignIn,
  signInAddress,
} from "../api/client";

export const gmailApiPage =
  "https://console.cloud.google.com/apis/library/gmail.googleapis.com";

type Problem = NonNullable<AppState["sign_in_problem"]>;
const problems: Record<Exclude<Problem, "api_not_enabled">, string> = {
  cancelled:
    "Google didn't finish signing you in. Check that you're signing in with the account you used to create the key, then try again.",
  intercepted: `${INTERCEPTED} Then sign in again.`,
  missing_access:
    "The app wasn't given full access to your email. Sign in again and allow everything Google asks for.",
  other_account:
    "You signed in with a different account, so nothing was changed. Sign in again with the account shown above. To use a different account, choose it or add it from the account menu.",
  already_added:
    "You signed in with an account that is already in the app, so nothing was changed. Sign in again with the account you want to add, or click Cancel to go back.",
  no_key:
    "The Google key for this account is missing or damaged. In the account menu, choose Add another account, then add this account again with a new key. Its choices and history are kept.",
  not_saved:
    "The sign-in couldn't be saved on this computer. Check that your disk has free space, then sign in again.",
};

/** The way to Google's sign-in page, and what went wrong with the last sign-in, if anything did. */
export function SignInWithGoogle({
  problem,
}: {
  problem: AppState["sign_in_problem"];
}) {
  if (problem === "api_not_enabled") return <ApiNotEnabled />;
  return (
    <>
      {problem && (
        <p className="problem" role="alert">
          {problems[problem]}
        </p>
      )}
      <Link className="primary button" href={signInAddress}>
        Sign in with Google
      </Link>
    </>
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
