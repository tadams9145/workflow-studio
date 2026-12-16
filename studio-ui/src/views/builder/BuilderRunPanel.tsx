import {
  FileJson,
  ChevronDown,
  ChevronRight,
  Clock3,
  FileText,
  Play,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Choice } from "@/components/ui/field";
import { formatAuthoringJson } from "@/workflow-authoring";
import { LogicValues } from "@/LogicFields";
import { RunInspector } from "@/common/RunInspector";
import { runStates } from "@/common/run-status";
import { pretty } from "@/common/workflow-json";
import { readRunInput } from "@/common/workflow-json";
import type { WorkspaceState } from "@/useStudioWorkspace";

export function BuilderRunPanel({
  api,
  busy,
  canSubmit,
  execute,
  inputEditsPending,
  inspect,
  issues,
  openRunHistory,
  receipt,
  run,
  runInput,
  runOpen,
  scenario,
  selectStep,
  refreshRun,
  setRunInput,
  setRunOpen,
  setScenario,
  setTypedRunInputs,
  spec,
  typedRunInputs,
  work,
}: WorkspaceState["runPanel"] & { spec: NonNullable<WorkspaceState["spec"]> }) {
  return (
    <section className="run-area" aria-labelledby="run-panel-toggle">
      <div className="run-dock">
        <Button
          id="run-panel-toggle"
          type="button"
          variant="ghost"
          aria-expanded={runOpen}
          aria-controls="run-panel-content"
          onClick={() => setRunOpen((open) => !open)}
        >
          <Play size={14} aria-hidden="true" />
          Test run
          {runOpen ? (
            <ChevronDown size={15} aria-hidden="true" />
          ) : (
            <ChevronRight size={15} aria-hidden="true" />
          )}
        </Button>
        {!runOpen && run && (
          <span className={`run-dock-status ${run.status}`}>
            {runStates[run.status].label}
          </span>
        )}
      </div>
      <div id="run-panel-content" hidden={!runOpen}>
        <div className="run-setup">
          <div className="run-setup-intro">
            <h2 id="test-run-inputs">Run inputs</h2>
            <p id="test-run-inputs-note">
              {spec.schema_version === 4
                ? "Choose an example or enter synthetic values for this run."
                : "Choose an example or edit the JSON to test the workflow with synthetic inputs."}
            </p>
          </div>
          <div className="run-inputs">
            {spec.id === "service-brief" &&
            spec.inputs.length === 1 &&
            spec.inputs[0].name === "case_id" &&
            spec.inputs[0].type === "string" &&
            !spec.inputs[0].format &&
            !spec.inputs[0].enum?.length ? (
              <Choice
                label="Demo scenario"
                value={scenario}
                onChange={(value) => {
                  setScenario(value);
                  setRunInput(pretty({ case_id: value }));
                }}
                items={[
                  {
                    value: "CASE-1042",
                    label: "Urgent case · AI draft",
                  },
                  {
                    value: "CASE-1043",
                    label: "Routine case · direct result",
                  },
                  {
                    value: "CASE-STALE",
                    label: "Stale case · safely blocked",
                  },
                ]}
              />
            ) : null}
            <Button
              variant="outline"
              disabled={!!busy}
              onClick={() =>
                setRunInput(formatAuthoringJson(spec.example_input))
              }
            >
              <FileJson size={16} aria-hidden="true" /> Use example inputs
            </Button>
            {spec.schema_version === 4 && (
              <Button
                variant="ghost"
                size="sm"
                type="button"
                onClick={() => setTypedRunInputs((current) => !current)}
              >
                {typedRunInputs ? "Edit JSON" : "Edit input fields"}
              </Button>
            )}
            {spec.schema_version === 4 && typedRunInputs ? (
              <fieldset
                className="logic-run-fields"
                disabled={!!busy}
                aria-label="Synthetic run input values"
              >
                <LogicValues
                  fields={spec.inputs}
                  values={readRunInput(runInput)}
                  onChange={(values) =>
                    setRunInput(formatAuthoringJson(values))
                  }
                />
              </fieldset>
            ) : (
              <Textarea
                aria-labelledby="test-run-inputs"
                aria-describedby="test-run-inputs-note"
                className="resize-none run-json"
                value={runInput}
                onChange={(e) => {
                  setRunInput(e.target.value);
                }}
                rows={3}
              />
            )}
          </div>
          <div className="run-setup-actions">
            <Button
              variant="outline"
              disabled={!!busy || !canSubmit || inputEditsPending}
              onClick={() => void work("Submitting", () => execute(true))}
            >
              <Clock3 size={16} aria-hidden="true" /> Queue durable run
            </Button>
          </div>
        </div>
        {issues.length > 0 && (
          <div className="validation-summary">
            <strong>
              {issues.length} workflow issue
              {issues.length === 1 ? "" : "s"}
            </strong>
            {issues.map(({ node_id, message }, index) =>
              node_id ? (
                <button
                  type="button"
                  key={index}
                  onClick={() => {
                    selectStep(node_id);
                    requestAnimationFrame(() =>
                      document.getElementById("step-inspector")?.focus(),
                    );
                  }}
                >
                  <code>{node_id}</code> {message}
                </button>
              ) : (
                <p key={index}>{message}</p>
              ),
            )}
          </div>
        )}
        {run ? (
          <RunInspector
            run={run}
            api={api}
            onRunOpen={openRunHistory}
            refresh={() =>
              void work("Refreshing run", () => refreshRun(run.id))
            }
            receipt={receipt}
            busy={busy}
            inspect={(id) => void work("Inspecting", () => inspect(run.id, id))}
          />
        ) : (
          <div className="run-empty">
            <span className="run-empty-icon">
              <FileText size={24} />
            </span>
            <div>
              <strong>Your first run starts here</strong>
              <p>
                Publish and run the workflow. Its saved result, path, and
                evidence will appear here.
              </p>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}
