import { Button } from "@/components/ui/button";

export function LoadMore({
  load,
  disabled,
  label = "Load more",
}: {
  load: (() => void | Promise<void>) | undefined;
  disabled: boolean;
  label?: string;
}) {
  return load ? (
    <Button
      type="button"
      variant="outline"
      disabled={disabled}
      onClick={() => void load()}
    >
      {label}
    </Button>
  ) : null;
}
