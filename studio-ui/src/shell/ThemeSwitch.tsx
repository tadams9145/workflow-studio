import { Monitor, Moon, Sun } from "lucide-react";
import { useState } from "react";
import {
  applyThemeChoice,
  browserStore,
  readThemeChoice,
  storeThemeChoice,
  type ThemeChoice,
} from "@/theme";

const choices: { value: ThemeChoice; label: string; Icon: typeof Moon }[] = [
  { value: "dark", label: "Dark", Icon: Moon },
  { value: "light", label: "Light", Icon: Sun },
  { value: "system", label: "Match system", Icon: Monitor },
];

/** Three native radios: one Tab stop, arrow keys move between themes. */
export function ThemeSwitch() {
  const [choice, setChoice] = useState<ThemeChoice>(() => readThemeChoice(browserStore()));
  const choose = (next: ThemeChoice) => {
    // The theme changes at once. Easing colours between two inverted palettes passes through
    // text too faint to read, so every element takes its new colours in one style pass with
    // transitions held off, and nothing is left to animate afterwards.
    const root = document.documentElement;
    root.classList.add("theme-switching");
    applyThemeChoice(root, next);
    void document.body.offsetHeight;
    root.classList.remove("theme-switching");
    storeThemeChoice(browserStore(), next);
    setChoice(next);
  };
  return (
    <fieldset className="theme-switch">
      <legend className="sr-only">Theme</legend>
      {choices.map(({ value, label, Icon }) => (
        <label key={value} title={label}>
          <input
            type="radio"
            name="workflow-studio-theme"
            value={value}
            checked={choice === value}
            onChange={() => choose(value)}
          />
          <Icon size={15} aria-hidden="true" />
          <span className="sr-only">{label}</span>
        </label>
      ))}
    </fieldset>
  );
}
