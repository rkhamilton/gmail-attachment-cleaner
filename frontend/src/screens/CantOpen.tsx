import { Button } from "react-aria-components";
import { switchAccount } from "../api/client";
import { ProblemReport } from "../components/ProblemReport";

/** For an account whose data on this computer can't be read. The menu still offers the others. */
export function CantOpen({ account }: { account: string }) {
  return (
    <>
      <h1>This account couldn't be opened</h1>
      <p>
        The app couldn't read its data for {account} on this computer. Your
        emails in Gmail are not affected, and you can still use your other
        accounts. Check that your disk has free space, then try again.
      </p>
      <Button
        className="primary"
        onPress={() => void switchAccount(account).catch(() => {})}
      >
        Try again
      </Button>
      <ProblemReport />
    </>
  );
}
