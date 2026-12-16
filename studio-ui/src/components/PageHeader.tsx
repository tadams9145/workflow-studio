import { forwardRef, type ReactNode } from "react";

/**
 * What opens a page: its only h1, one muted line saying what the page holds, and the page's
 * own actions at the row's end. The row wraps at narrow widths. A view that focuses its
 * heading on navigation passes the ref, id and tabIndex, which go to the h1 itself.
 */
export const PageHeader = forwardRef<
  HTMLHeadingElement,
  {
    title: ReactNode;
    description?: ReactNode;
    actions?: ReactNode;
    id?: string;
    tabIndex?: number;
  }
>(function PageHeader({ title, description, actions, id, tabIndex }, ref) {
  return (
    <header className="page-header">
      <div className="page-header-text">
        <h1 ref={ref} id={id} tabIndex={tabIndex}>
          {title}
        </h1>
        {description && (
          <p className="page-header-description">{description}</p>
        )}
      </div>
      {actions && <div className="page-header-actions">{actions}</div>}
    </header>
  );
});
