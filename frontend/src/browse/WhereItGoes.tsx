import { Icon } from "../components/Icon";

/** What cleaning does with an email: the copy and the original, said the same way everywhere it matters. */
export function WhereItGoes() {
  return (
    <div className="where">
      <div className="where-email">
        <span className="where-icon">
          <Icon name="email" size={20} />
        </span>
        <div>
          <strong>A cleaned copy replaces the original email</strong>
          <p>
            The copy has the same text, date, people and labels, and is in the
            same conversation. A short note in it lists the files that were
            removed or downsized.
          </p>
        </div>
      </div>
      <div>
        <span className="where-icon">
          <Icon name="trash" size={20} />
        </span>
        <div>
          <strong>The original email moves to Gmail's Trash</strong>
          <p>
            The original still has its files. Gmail permanently deletes it after
            30 days, freeing the space in your account.
          </p>
        </div>
      </div>
    </div>
  );
}
