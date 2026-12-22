import { Icon } from "../components/Icon";

/** Where a cleaned email and its original are, said the same way everywhere it matters. */
export function WhereItGoes() {
  return (
    <div className="where">
      <div className="where-email">
        <span className="where-icon">
          <Icon name="email" size={20} />
        </span>
        <div>
          <strong>The email stays in its conversation</strong>
          <p>
            Same text, date and people. A short note lists the files that were
            removed or made smaller.
          </p>
        </div>
      </div>
      <div>
        <span className="where-icon">
          <Icon name="trash" size={20} />
        </span>
        <div>
          <strong>The original waits in Gmail's Trash</strong>
          <p>
            It still has its files, in case you undo. Gmail deletes it after 30
            days, and the space comes back.
          </p>
        </div>
      </div>
    </div>
  );
}
