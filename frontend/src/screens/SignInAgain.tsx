import { Link } from "react-aria-components";
import { signInAddress } from "../api/client";

export function SignInAgain({ account }: { account: string | null }) {
  return (
    <>
      <h1>Sign in again</h1>
      <p>
        Google signed the app out of {account ?? "your account"}. This happens
        occasionally. Your emails and choices are not affected.
      </p>
      <Link className="primary button" href={signInAddress}>
        Sign in with Google
      </Link>
    </>
  );
}
