import { Button, Link } from "react-aria-components";
import { type AppState, retrySignIn, signInAddress } from "../api/client";

export const gmailApiPage =
  "https://console.cloud.google.com/apis/library/gmail.googleapis.com";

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
          {problem === "cancelled"
            ? "Google didn't finish signing you in. Check that you're signing in with the account you used to create the key, then try again."
            : "The app wasn't given full access to your email. Sign in again and allow everything Google asks for."}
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
