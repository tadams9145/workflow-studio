import type { ReactNode } from "react";
import {
  Select as SelectRoot,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "./select";

export function Field({
  label,
  children,
  hint,
  htmlFor,
}: {
  label: string;
  children: ReactNode;
  hint?: string;
  htmlFor?: string;
}) {
  return (
    <div className="field">
      {htmlFor ? (
        <label className="field-label" htmlFor={htmlFor}>
          {label}
        </label>
      ) : (
        <div className="field-label">{label}</div>
      )}
      {children}
      {hint && <p className="field-hint">{hint}</p>}
    </div>
  );
}
export function Choice({
  value,
  onChange,
  onOpenChange,
  items,
  label,
  placeholder = "Select…",
  disabled = false,
  required,
  invalid,
  describedBy,
}: {
  value: string;
  onChange: (value: string) => void;
  onOpenChange?: (open: boolean) => void;
  items: { value: string; label: string }[];
  label: string;
  placeholder?: string;
  disabled?: boolean;
  /** Marks the choice as one that must be made. */
  required?: boolean;
  /** Marks the choice as refused, with `describedBy` naming the refusal shown beside it. */
  invalid?: boolean;
  describedBy?: string;
}) {
  return (
    <SelectRoot
      value={value}
      onValueChange={onChange}
      onOpenChange={onOpenChange}
      disabled={disabled}
    >
      <SelectTrigger
        aria-label={label}
        aria-required={required ? "true" : undefined}
        aria-invalid={invalid ? true : undefined}
        aria-describedby={describedBy}
      >
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent>
        {items.map((i) => (
          <SelectItem key={i.value} value={i.value}>
            {i.label}
          </SelectItem>
        ))}
      </SelectContent>
    </SelectRoot>
  );
}
