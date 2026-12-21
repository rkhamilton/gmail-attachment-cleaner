import { Link } from "react-aria-components";
import { signInAddress } from "../api/client";

export function SignInAgain({ account }: { account: string | null }) {
  return (
    <>
      <h1>Please sign in again</h1>
      <p>
        Google has signed the app out of {account ?? "your account"}. This
        happens from time to time. Nothing has been lost.
      </p>
      <Link className="primary button" href={signInAddress}>
        Sign in with Google
      </Link>
    </>
  );
}
