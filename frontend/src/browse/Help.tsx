import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import { OFFERED } from "./marks";
import { WhereItGoes } from "./WhereItGoes";

const SHORTCUTS: [string, string][] = [
  ["↑ ↓", "Move between emails"],
  ["Shift + ↑ ↓", "Select several"],
  ["← →", "Move between files"],
  ["Space", "Select or deselect"],
  ["Enter", "Open the file"],
  ["Esc", "Close what's open, or clear the selection"],
  ["K", "Keep files"],
  ["R", "Remove files"],
  ...(OFFERED.includes("downsize")
    ? [["D", "Downsize"] as [string, string]]
    : []),
  ["U", "Not decided yet"],
  ["G", "Open in Gmail"],
  ["/", "Search"],
  ["?", "Show this help"],
];

export function Help({
  open,
  onOpen,
}: {
  open: boolean;
  onOpen: (open: boolean) => void;
}) {
  return (
    <>
      <Button className="quiet small-button" onPress={() => onOpen(true)}>
        Help
      </Button>
      <ModalOverlay isOpen={open} onOpenChange={onOpen} isDismissable>
        <Modal className="react-aria-Modal wide">
          <Dialog>
            <Heading slot="title">How it works</Heading>
            <p>
              Choose emails, clean them, and get the space back. When an email
              is cleaned:
            </p>
            <WhereItGoes />
            <h3>Keyboard shortcuts</h3>
            <dl className="shortcuts">
              {SHORTCUTS.map(([key, does]) => (
                <div key={key}>
                  <dt>
                    <kbd>{key}</kbd>
                  </dt>
                  <dd>{does}</dd>
                </div>
              ))}
            </dl>
            <p className="small">
              K, R and U apply to every selected email, or to the current one if
              none is selected.
            </p>
            <div className="dialog-actions">
              <Button onPress={() => onOpen(false)}>Close</Button>
            </div>
          </Dialog>
        </Modal>
      </ModalOverlay>
    </>
  );
}
