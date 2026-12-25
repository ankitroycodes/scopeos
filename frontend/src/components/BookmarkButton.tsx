interface Props {
  active: boolean;
  busy?: boolean;
  onClick: () => void;
  withLabel?: boolean;
  className?: string;
}

export default function BookmarkButton({ active, busy = false, onClick, withLabel = false, className = "" }: Props) {
  return (
    <button
      type="button"
      className={`bookmark-btn ${active ? "active" : ""} ${withLabel ? "with-label" : ""} ${className}`}
      aria-pressed={active}
      aria-label={active ? "Remove bookmark" : "Bookmark issue"}
      title={active ? "Remove bookmark" : "Bookmark issue"}
      disabled={busy}
      onClick={(event) => {
        event.stopPropagation();
        onClick();
      }}
    >
      <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
        <path
          d="M6.5 3.75h11a1 1 0 0 1 1 1v15.5l-6.5-4.2-6.5 4.2V4.75a1 1 0 0 1 1-1Z"
          fill={active ? "currentColor" : "none"}
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinejoin="round"
        />
      </svg>
      {withLabel && <span>{busy ? "Saving…" : active ? "Saved" : "Save"}</span>}
    </button>
  );
}
