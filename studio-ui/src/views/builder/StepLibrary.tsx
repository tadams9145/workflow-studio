import { Plus, Search, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Choice } from "@/components/ui/field";
import type { CatalogItem } from "@/types";
import { ProviderIcon } from "@/provider-identity";
import { WorkflowGlyph } from "@/workflow-icons";
import { operationCategory } from "@/common/WorkflowNode";
import type { WorkspaceState } from "@/useStudioWorkspace";

export function StepLibrary({
  activeProvider,
  add,
  api,
  busy,
  canApproveTool,
  cannotAdd,
  catalogProviders,
  identity,
  libraryOpen,
  librarySearch,
  openLogic,
  registerTrigger,
  search,
  setCatalog,
  setNotice,
  setProviderFilter,
  setRegisterOpen,
  setSearch,
  spec,
  visibleCatalog,
  visibleFlowSteps,
  work,
}: WorkspaceState["stepLibrary"] & {
  spec: NonNullable<WorkspaceState["spec"]>;
}) {
  return (
    <aside
      id="step-library"
      className="catalog-panel"
      aria-labelledby="step-library-heading"
      hidden={!libraryOpen}
    >
      <div className="panel-heading">
        <h2 id="step-library-heading">Step library</h2>
      </div>
      <div className="search-field">
        <Search size={15} aria-hidden="true" />
        <Input
          ref={librarySearch}
          aria-label="Search steps"
          placeholder="Search steps"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
        />
        {search && (
          <button
            type="button"
            onClick={() => {
              setSearch("");
              librarySearch.current?.focus();
            }}
            aria-label="Clear step search"
          >
            <X size={14} aria-hidden="true" />
          </button>
        )}
      </div>
      <div className="provider-filter">
        <Choice
          label="Filter by provider"
          value={activeProvider}
          onChange={setProviderFilter}
          items={catalogProviders.options}
        />
      </div>
      {visibleCatalog.length > 0 && (
        <>
          <h3 className="section-label">
            Operations <span>{visibleCatalog.length}</span>
          </h3>
          <div className="catalog-list">
            {visibleCatalog.map(({ item, identity }) => {
              const { operation } = item;
              const category = operationCategory(operation.connection);
              return (
                <div key={operation.id} className="catalog-item">
                  <button
                    type="button"
                    disabled={cannotAdd || item.status !== "approved"}
                    onClick={() => add(operation)}
                  >
                    <span className="catalog-icon" data-category={category}>
                      <ProviderIcon
                        connection={operation.connection}
                        size={18}
                      />
                    </span>
                    <span>
                      <strong>{operation.label}</strong>
                      <small>
                        {identity.service} · {identity.mode}
                      </small>
                    </span>
                    <Plus size={14} aria-hidden="true" />
                  </button>
                  {item.status === "draft" && canApproveTool && (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={!!busy}
                      onClick={() =>
                        void work("Approving", async () => {
                          await api(
                            `/operations/${operation.id}/approve`,
                            "POST",
                            {},
                          );
                          setCatalog(await api<CatalogItem[]>("/catalog"));
                          setNotice(
                            "Synthetic endpoint approved for this workspace.",
                          );
                        })
                      }
                    >
                      Approve fixture
                    </Button>
                  )}
                </div>
              );
            })}
          </div>
        </>
      )}
      {visibleFlowSteps.length > 0 && (
        <>
          <h3 className="section-label">Flow control</h3>
          <div className="flow-step-list">
            {visibleFlowSteps.map(({ kind, label }) => {
              return (
                <button
                  type="button"
                  key={kind}
                  className="utility-step"
                  disabled={cannotAdd}
                  onClick={(event) => {
                    if (kind === "logic") openLogic(event.currentTarget);
                    else add(undefined, kind);
                  }}
                >
                  <span className="catalog-icon" data-category={kind}>
                    <WorkflowGlyph kind={kind} />
                  </span>
                  <span>{label}</span>
                  <Plus size={14} aria-hidden="true" />
                </button>
              );
            })}
          </div>
        </>
      )}
      {!visibleCatalog.length && !visibleFlowSteps.length && (
        <p className="empty-copy" role="status">
          {activeProvider === "all"
            ? "No matching steps. Clear the search to see the catalog."
            : "No matching steps. Clear the search or change the provider filter."}
        </p>
      )}
      {spec.nodes.length >= 20 && (
        <p className="section-description">
          Remove a step to add another. This workflow has reached the 20-step
          limit.
        </p>
      )}
      <Button
        variant="outline"
        className="register-button"
        size="sm"
        ref={registerTrigger}
        disabled={!!busy || !identity.permissions.includes("author")}
        onClick={() => setRegisterOpen(true)}
      >
        <Plus size={15} aria-hidden="true" /> Register endpoint
      </Button>
    </aside>
  );
}
