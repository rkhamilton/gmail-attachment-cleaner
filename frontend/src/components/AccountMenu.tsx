import { useState } from "react";
import {
  Button,
  Dialog,
  Header as MenuHeader,
  Heading,
  Menu,
  MenuItem,
  MenuSection,
  MenuTrigger,
  Modal,
  ModalOverlay,
  Popover,
} from "react-aria-components";
import {
  type AppState,
  addAccount,
  signOut,
  switchAccount,
} from "../api/client";
import { saveInTurn } from "../browse/list";

/** The account shown, with the others, adding one, and signing out. */
export function AccountMenu({
  account,
  state,
}: {
  account: string;
  state: AppState;
}) {
  const [confirming, setConfirming] = useState(false);
  const others = state.accounts.filter((a) => a.address !== account);
  const signedIn = state.accounts.some(
    (a) => a.address === account && a.signed_in,
  );
  const [refused, setRefused] = useState(false);
  const [leaving, setLeaving] = useState(false);
  const busy = state.run?.phase === "working";
  const heading = busy
    ? "You can switch accounts or sign out when the current task finishes."
    : state.run
      ? "Switching accounts or signing out stops the current task. An email in progress is finished when you open this account again."
      : "Other accounts";

  // Closing the account can take a while, so a second click must not ask again.
  const leave = (close: () => void) => {
    setLeaving(true);
    void saveInTurn(signOut)
      .then(close, () => setRefused(true))
      .finally(() => setLeaving(false));
  };

  // After any choices still being saved. If it's refused, because cleaning has just started, the menu says so.
  const change = (request: () => Promise<void>) =>
    void saveInTurn(request).catch(() => {});

  return (
    <>
      <MenuTrigger>
        <Button className="account" aria-label={`Account: ${account}`}>
          <span className="account-letter">
            {account.charAt(0).toUpperCase()}
          </span>
          <span className="account-address">{account}</span>
        </Button>
        <Popover placement="bottom end">
          <Menu
            aria-label="Account"
            disabledKeys={
              busy
                ? ["sign-out", "add", ...others.map((a) => `to:${a.address}`)]
                : []
            }
          >
            <MenuSection>
              <MenuHeader>
                {signedIn ? "Signed in as" : "Signed out of"} {account}
              </MenuHeader>
              {state.session && (
                <MenuItem
                  id="sign-out"
                  onAction={() => {
                    setRefused(false);
                    setConfirming(true);
                  }}
                >
                  Sign out
                </MenuItem>
              )}
            </MenuSection>
            <MenuSection>
              <MenuHeader>{heading}</MenuHeader>
              {others.map(({ address, signed_in }) => (
                <MenuItem
                  key={address}
                  id={`to:${address}`}
                  textValue={address}
                  onAction={() => change(() => switchAccount(address))}
                >
                  {address}
                  {!signed_in && (
                    <span className="menu-note"> (signed out)</span>
                  )}
                </MenuItem>
              ))}
              <MenuItem id="add" onAction={() => change(addAccount)}>
                Add another account
              </MenuItem>
            </MenuSection>
          </Menu>
        </Popover>
      </MenuTrigger>

      <ModalOverlay
        isOpen={confirming}
        onOpenChange={setConfirming}
        isDismissable
      >
        <Modal>
          <Dialog role="alertdialog">
            {({ close }) => (
              <>
                <Heading slot="title">Sign out of {account}?</Heading>
                <p>
                  Your emails are not affected. The app keeps its list of emails
                  and your choices on this computer.
                </p>
                {refused && (
                  <p className="problem" role="alert">
                    The app couldn't sign out. If it is cleaning or undoing,
                    wait until that finishes, then try again.
                  </p>
                )}
                <div className="dialog-actions">
                  <Button onPress={close}>Cancel</Button>
                  <Button
                    className="primary"
                    isDisabled={leaving}
                    onPress={() => leave(close)}
                  >
                    Sign out
                  </Button>
                </div>
              </>
            )}
          </Dialog>
        </Modal>
      </ModalOverlay>
    </>
  );
}
