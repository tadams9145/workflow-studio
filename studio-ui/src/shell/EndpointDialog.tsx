import { Loader2, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Choice, Field } from "@/components/ui/field";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { WorkspaceState } from "@/useStudioWorkspace";

export function EndpointDialog({
  busy,
  error,
  opConnection,
  opId,
  opInput,
  opName,
  opOutput,
  register,
  registerOpen,
  registerTrigger,
  setOpConnection,
  setOpId,
  setOpInput,
  setOpName,
  setOpOutput,
  setRegisterOpen,
  work,
}: WorkspaceState["endpointDialog"]) {
  return (
    <Dialog open={registerOpen} onOpenChange={setRegisterOpen}>
      <DialogContent
        className="endpoint-dialog"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          registerTrigger.current?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>Register a synthetic endpoint</DialogTitle>
          <DialogDescription>
            Define a reusable contract and its local response. No URL,
            credential, or external connection is needed.
          </DialogDescription>
        </DialogHeader>
        <form
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void work("Registering", register);
          }}
        >
          <div className="dialog-form">
            <Field label="Display name">
              <Input
                aria-label="Endpoint display name"
                value={opName}
                onChange={(e) => setOpName(e.target.value)}
              />
            </Field>
            <Field
              label="Operation ID"
              hint="Lowercase identifier with a version, for example policy.lookup.v1."
            >
              <Input
                aria-label="Operation ID"
                value={opId}
                onChange={(e) => setOpId(e.target.value)}
              />
            </Field>
            <Field label="Connection contract">
              <Choice
                label="Endpoint connection contract"
                value={opConnection}
                onChange={setOpConnection}
                items={[
                  {
                    value: "snowflake-fixture",
                    label: "Snowflake · synthetic",
                  },
                  {
                    value: "azure-function-fixture",
                    label: "Azure Functions · synthetic",
                  },
                ]}
              />
            </Field>
            <Field
              label="Example request"
              hint="Flat JSON object. Field types are derived from this example."
            >
              <Textarea
                aria-label="Example request"
                className="resize-none"
                value={opInput}
                onChange={(e) => setOpInput(e.target.value)}
                rows={3}
              />
            </Field>
            <Field label="Fixture response">
              <Textarea
                aria-label="Fixture response"
                className="resize-none"
                value={opOutput}
                onChange={(e) => setOpOutput(e.target.value)}
                rows={3}
              />
            </Field>
            {error && (
              <p className="inline-error" role="alert">
                {error}
              </p>
            )}
          </div>
          <DialogFooter>
            <Button
              type="button"
              variant="outline"
              onClick={() => setRegisterOpen(false)}
            >
              Cancel
            </Button>
            <Button type="submit" disabled={!!busy}>
              {busy ? (
                <Loader2 size={15} className="spin" />
              ) : (
                <Plus size={15} />
              )}{" "}
              Save endpoint draft
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
