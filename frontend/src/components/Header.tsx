import { type ReactNode, useState } from "react";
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
import { signOut } from "../api/client";
import { Icon } from "./Icon";

/** The top of every page: the app's name, the steps, help and the account. */
export function Header({
  account,
  children,
  help,
}: {
  account: string | null; // null until signed in
  children?: ReactNode;
  help?: ReactNode;
}) {
  const [confirming, setConfirming] = useState(false);

  return (
    <header className="top">
      <span className="app-name">
        <span className="app-mark">
          <Icon name="attachment" />
        </span>
        Gmail Attachment Cleaner
      </span>
      {children}
      <span className="top-end">
        {help}
        {account && (
          <MenuTrigger>
            <Button className="account" aria-label={`Account: ${account}`}>
              <span className="account-letter">
                {account.charAt(0).toUpperCase()}
              </span>
              <span className="account-address">{account}</span>
            </Button>
            <Popover placement="bottom end">
              <Menu
                onAction={(key) => key === "sign-out" && setConfirming(true)}
              >
                <MenuSection>
                  <MenuHeader>Signed in as {account}</MenuHeader>
                  <MenuItem id="sign-out">Sign out</MenuItem>
                </MenuSection>
              </Menu>
            </Popover>
          </MenuTrigger>
        )}
      </span>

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
                <div className="dialog-actions">
                  <Button onPress={close}>Cancel</Button>
                  <Button
                    className="primary"
                    onPress={() => void signOut().then(close)}
                  >
                    Sign out
                  </Button>
                </div>
              </>
            )}
          </Dialog>
        </Modal>
      </ModalOverlay>
    </header>
  );
}
