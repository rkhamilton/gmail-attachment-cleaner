import type { AppState } from "../api/client";
import { SignInWithGoogle } from "./SignInWithGoogle";

/** For an account that is signed out, by the person or by Google. */
export function SignIn({ state }: { state: AppState }) {
  return (
    <>
      <h1>Sign in again</h1>
      <p>
        The app is signed out of {state.account}. Google sometimes ends a
        sign-in, for example after a password change. Your emails and choices
        are not affected.
      </p>
      <SignInWithGoogle problem={state.sign_in_problem} />
    </>
  );
}
