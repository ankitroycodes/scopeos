import type { FeedbackState, IssueFeedback, RankedIssue } from "../types";
import { feedbackStateLabel } from "../lib/feedback";

interface Props {
  ranked: RankedIssue;
  feedback?: IssueFeedback;
  busy?: boolean;
  onSetFeedback: (issue: RankedIssue, state: FeedbackState) => void;
  onRemoveFeedback: (feedback: IssueFeedback) => void;
  className?: string;
}

export default function FeedbackActions({
  ranked,
  feedback,
  busy = false,
  onSetFeedback,
  onRemoveFeedback,
  className = "",
}: Props) {
  const stop = (event: { stopPropagation: () => void }) => event.stopPropagation();
  if (feedback) {
    return (
      <div className={`feedback-actions ${className}`}>
        <span className={`tag ${feedback.state === "done" ? "ok" : "peach"}`} title={`Feedback recorded: ${feedbackStateLabel(feedback.state)}`}>
          {feedbackStateLabel(feedback.state)}
        </span>
        <button
          type="button"
          className="btn ghost sm feedback-undo"
          disabled={busy}
          title="Undo this decision — the issue will appear in future scans again"
          onClick={(event) => {
            stop(event);
            onRemoveFeedback(feedback);
          }}
        >
          {busy ? "Undoing…" : "Undo"}
        </button>
      </div>
    );
  }
  return (
    <div className={`feedback-actions ${className}`}>
      <button
        type="button"
        className="btn ghost sm feedback-done"
        disabled={busy}
        title="Mark as done — hide this issue from future scan results"
        onClick={(event) => {
          stop(event);
          onSetFeedback(ranked, "done");
        }}
      >
        Done
      </button>
      <button
        type="button"
        className="btn ghost sm feedback-skip"
        disabled={busy}
        title="Not interested — hide this issue from future scan results"
        onClick={(event) => {
          stop(event);
          onSetFeedback(ranked, "not_interested");
        }}
      >
        Not interested
      </button>
    </div>
  );
}
