import { type ReactNode, useState } from "react";
import {
  Button,
  Dialog,
  Heading,
  Menu,
  MenuItem,
  MenuTrigger,
  Modal,
  ModalOverlay,
  Popover,
} from "react-aria-components";
import { signOut } from "../api/client";

export function Header({
  account,
  children,
}: {
  account: string;
  children?: ReactNode;
}) {
  const [confirming, setConfirming] = useState(false);

  return (
    <header>
      <span className="app-name">Gmail Attachment Cleaner</span>
      {children}
      <MenuTrigger>
        <Button className="account" aria-label={`Account: ${account}`}>
          {account} ▾
        </Button>
        <Popover>
          <Menu onAction={(key) => key === "sign-out" && setConfirming(true)}>
            <MenuItem id="sign-out">Sign out</MenuItem>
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
                  Your email stays as it is, and the app keeps what it has found
                  so far.
                </p>
                <div className="actions">
                  <Button
                    className="primary"
                    onPress={() => void signOut().then(close)}
                  >
                    Sign out
                  </Button>
                  <Button onPress={close}>Cancel</Button>
                </div>
              </>
            )}
          </Dialog>
        </Modal>
      </ModalOverlay>
    </header>
  );
}
