import { Eye, EyeOff } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field } from "@/components/ui/field";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { WorkspaceState } from "@/useStudioWorkspace";

export function IdentityDialog({
  accessCode,
  accessRef,
  busy,
  error,
  identityOpen,
  identityTrigger,
  setAccessCode,
  setIdentityOpen,
  setShowAccessCode,
  setSwitchNote,
  showAccessCode,
  switchNote,
  switchIdentity,
  switchWorkflows,
}: WorkspaceState["identityDialog"]) {
  return (
    <Dialog
      open={identityOpen}
      onOpenChange={(open) => {
        if (!busy) {
          setIdentityOpen(open);
          if (!open) {
            setSwitchNote("");
            setAccessCode("");
            setShowAccessCode(false);
          }
        }
      }}
    >
      <DialogContent
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          identityTrigger.current?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>Switch synthetic identity</DialogTitle>
          <DialogDescription>
            Use a temporary fixture access code printed by this local server.
            These identities simulate permissions; they are not enterprise
            sign-in.
          </DialogDescription>
        </DialogHeader>
        <form
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            switchIdentity();
          }}
        >
          <Field label="Fixture access code" htmlFor="fixture-access-code">
            <div className="fixture-code">
              <Input
                id="fixture-access-code"
                ref={accessRef}
                type={showAccessCode ? "text" : "password"}
                value={accessCode}
                autoComplete="off"
                onChange={(event) => setAccessCode(event.target.value)}
              />
              <Button
                type="button"
                variant="outline"
                aria-label={
                  showAccessCode ? "Hide access code" : "Show access code"
                }
                onClick={() => setShowAccessCode(!showAccessCode)}
              >
                {showAccessCode ? <EyeOff size={16} /> : <Eye size={16} />}
              </Button>
            </div>
          </Field>
          {switchNote && (
            <p role="alert" className="review-error">
              {switchNote}
            </p>
          )}
          {switchWorkflows.length > 0 && (
            <div>
              <p>Work is still held in:</p>
              <ul>
                {switchWorkflows.map(({ id, name }) => (
                  <li key={id}>{name}</li>
                ))}
              </ul>
            </div>
          )}
          {error && (
            <p role="alert" className="review-error">
              {error}
            </p>
          )}
          <DialogFooter>
            <Button type="submit" disabled={!!busy}>
              Use fixture identity
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
