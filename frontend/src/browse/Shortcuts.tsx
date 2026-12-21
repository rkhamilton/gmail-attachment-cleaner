import {
  Button,
  Dialog,
  Heading,
  Modal,
  ModalOverlay,
} from "react-aria-components";
import { OFFERED } from "./marks";

const SHORTCUTS: [string, string][] = [
  ["↑ ↓", "Move between emails"],
  ["Shift + ↑ ↓", "Select several"],
  ["← →", "Move between attachments"],
  ["Space", "Select or deselect"],
  ["Enter", "Preview the attachment"],
  ["Esc", "Close the preview, or clear the selection"],
  ["K", "Mark Keep"],
  ["R", "Mark Remove attachments"],
  ...(OFFERED.includes("downsize")
    ? [["D", "Mark Downsize"] as [string, string]]
    : []),
  ["U", "Mark Unreviewed"],
  ["G", "Open in Gmail"],
  ["/", "Search"],
  ["?", "Show this list"],
];

export function Shortcuts({
  open,
  onOpen,
}: {
  open: boolean;
  onOpen: (open: boolean) => void;
}) {
  return (
    <>
      <Button
        className="help"
        aria-label="Keyboard shortcuts"
        onPress={() => onOpen(true)}
      >
        ?
      </Button>
      <ModalOverlay isOpen={open} onOpenChange={onOpen} isDismissable>
        <Modal>
          <Dialog>
            <Heading slot="title">Keyboard shortcuts</Heading>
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
            <p className="hint">
              K, R and U mark every selected email, or the current one if none
              is selected.
            </p>
            <Button onPress={() => onOpen(false)}>Close</Button>
          </Dialog>
        </Modal>
      </ModalOverlay>
    </>
  );
}
