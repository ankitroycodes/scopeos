import { createContext, useContext } from "react";
import { IconGithub, IconSettings } from "./icons";

export const TopBarActionsContext = createContext<{ openSettings?: () => void }>({});

interface Props {
  crumb: string;
  /** Optional back affordance rendered before the breadcrumb (used on detail pages). */
  back?: { label: string; onClick: () => void };
}

export default function TopBar({ crumb, back }: Props) {
  const { openSettings } = useContext(TopBarActionsContext);
  return (
    <div className="top">
      {back && (
        <button type="button" className="top-back" onClick={back.onClick}>
          <span aria-hidden="true">←</span> {back.label}
        </button>
      )}
      <div className="crumbs">
        <span>Workspace</span>
        <span className="crumb-sep" aria-hidden="true">
          /
        </span>
        <b>{crumb}</b>
      </div>
      <div className="top-actions">
        {openSettings && (
          <button type="button" className="top-action" onClick={openSettings} aria-label="Open connection settings">
            <IconSettings size={15} />
            <span className="top-action-label">Settings</span>
          </button>
        )}
        <a className="gh top-action" href="https://github.com" target="_blank" rel="noreferrer noopener">
          <IconGithub size={15} />
          <span className="top-action-label">GitHub</span>
          <span className="top-action-ext" aria-hidden="true">
            ↗
          </span>
        </a>
        <span className="top-avatar" title="Local workspace" aria-hidden="true">
          S
        </span>
      </div>
    </div>
  );
}
