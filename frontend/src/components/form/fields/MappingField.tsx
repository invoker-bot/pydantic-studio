import { useEffect, useState } from "react";

import type { FormNodeData, MappingNodeData } from "@/api/schemas";
import { useApplyMutation } from "@/api/mutations";
import { useOperationPending } from "@/api/operationCoordinator";
import { ContainerConstraintChips } from "@/components/form/chrome/ContainerConstraintChips";
import { Description } from "@/components/form/chrome/Description";
import {
  FieldError,
  clearFieldError,
  fieldErrorControlProps,
} from "@/components/form/chrome/FieldError";
import { FieldHeader } from "@/components/form/chrome/FieldHeader";
import { FieldRow } from "@/components/form/chrome/FieldRow";
import { RequiredBadge } from "@/components/form/chrome/RequiredBadge";
import { TypeBadge } from "@/components/form/chrome/TypeBadge";
import {
  fieldAnchorId,
  hasErrorAt,
  hasReadonlyUnder,
  useFormFlags,
} from "@/components/form/errors";
import { FormField } from "@/components/form/FormField";
import {
  MappingKeyDraftEditor,
  initialMappingKeyDraft,
  mappingKeyDescriptorError,
  mappingKeyDraftFromNode,
  type MappingKeyDraft,
} from "@/components/form/fields/MappingKeyDraftEditor";
import { childPath } from "@/components/form/path";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";

function nodeWireValue(node: FormNodeData): unknown {
  if (node.kind === "sequence") return node.items.map(nodeWireValue);
  if ("value" in node) return node.value;
  return undefined;
}

function entryKey(node: FormNodeData): string {
  if (node.kind === "secret") return "••••••••";
  if (
    node.kind === "group" ||
    node.kind === "mapping" ||
    node.kind === "union"
  ) {
    return "[structured key]";
  }
  const value = nodeWireValue(node);
  if (value === "") return '""';
  if (value === null) return "null";
  if (value === undefined) return "[unset key]";
  if (typeof value === "string") return value;
  const encoded = JSON.stringify(value);
  return encoded === undefined ? String(value) : encoded;
}

function removeEntryLabel(node: FormNodeData, index: number): string {
  if (
    node.kind === "secret" ||
    node.kind === "sequence" ||
    node.kind === "group" ||
    node.kind === "mapping" ||
    node.kind === "union"
  ) {
    return `remove entry ${index + 1}`;
  }
  return `remove entry ${entryKey(node)}`;
}

function sameDraft(left: MappingKeyDraft, right: MappingKeyDraft): boolean {
  if (left === null || right === null) return left === right;
  return (
    left.choiceIndex === right.choiceIndex &&
    JSON.stringify(left.value) === JSON.stringify(right.value)
  );
}

export function MappingField({
  node,
  path,
}: { node: MappingNodeData; path: string }) {
  const mutation = useApplyMutation();
  const operationPending = useOperationPending();
  const flags = useFormFlags();
  const [structureError, setStructureError] = useState<string | null>(null);
  const [draftOpen, setDraftOpen] = useState(false);
  const [draft, setDraft] = useState<MappingKeyDraft>(null);
  const readonlyStructure = hasReadonlyUnder(flags, path);
  const structureDisabled = operationPending || readonlyStructure;
  const structureErrorPath = `${path}.structure`;
  const keyDescriptorErrorPath = `${path}.key_descriptor`;
  const localDescriptorError = mappingKeyDescriptorError(node.key_descriptor);
  const descriptorError = node.key_descriptor_error ?? localDescriptorError;
  const keyDescriptorUnavailable = descriptorError !== null;
  const entryCount = node.entries.length;
  const atMinLength = node.min_length !== null && entryCount <= node.min_length;
  const atMaxLength = node.max_length !== null && entryCount >= node.max_length;

  const structuralErrorProps = fieldErrorControlProps(
    structureError,
    structureErrorPath,
  );
  const keyDescriptorErrorProps = fieldErrorControlProps(
    descriptorError,
    keyDescriptorErrorPath,
  );
  const onStructureError = (error: unknown) =>
    setStructureError(error instanceof Error ? error.message : String(error));
  const onOpenAdd = () => {
    if (keyDescriptorUnavailable || node.key_descriptor === null) return;
    setDraft(initialMappingKeyDraft(node.key_descriptor));
    setStructureError(null);
    setDraftOpen(true);
  };
  const onConfirmAdd = () => {
    if (draft === null || node.key_descriptor === null) return;
    mutation.mutate(
      {
        op: "add_entry",
        path,
        key: draft.value,
        ...(draft.choiceIndex === undefined
          ? {}
          : { key_choice_index: draft.choiceIndex }),
      },
      {
        onSuccess: () => {
          setStructureError(null);
          setDraft(null);
          setDraftOpen(false);
        },
        onError: onStructureError,
      },
    );
  };
  const onCancelAdd = () => {
    setDraft(null);
    setDraftOpen(false);
    setStructureError(null);
  };
  const onRemove = (index: number) =>
    mutation.mutate(
      { op: "remove_entry", path, index },
      { onSuccess: () => setStructureError(null), onError: onStructureError },
    );

  return (
    <FieldRow>
      <FieldHeader>
        <Label className="text-sm font-medium">{node.name}</Label>
        <TypeBadge node={node} />
        {node.required && <RequiredBadge />}
        <ContainerConstraintChips constraints={node} />
        <span className="text-xs text-zinc-400">
          {entryCount} {entryCount === 1 ? "entry" : "entries"}
        </span>
      </FieldHeader>
      {node.description && <Description>{node.description}</Description>}
      <div className="space-y-2">
        {node.entries.map(([keyNode, valueNode], index) => (
          <MappingEntry
            key={index}
            keyNode={keyNode}
            valueNode={valueNode}
            descriptor={node.key_descriptor}
            existingKeyNodes={node.entries
              .filter((_, candidateIndex) => candidateIndex !== index)
              .map(([candidate]) => candidate)}
            mappingPath={path}
            entryIndex={index}
            valuePath={childPath(path, index)}
            onRemove={() => onRemove(index)}
            removeDisabled={structureDisabled || atMinLength}
            removeErrorProps={structuralErrorProps}
            keyDisabled={structureDisabled || keyDescriptorUnavailable}
            keyDescriptorError={descriptorError}
            keyDescriptorErrorPath={keyDescriptorErrorPath}
          />
        ))}
        {draftOpen && node.key_descriptor !== null && (
          <div className="space-y-2 rounded-md border border-zinc-200 bg-zinc-50 p-3">
            <Label className="text-xs font-medium">New key</Label>
            <MappingKeyDraftEditor
              key={`${node.name}:new-key`}
              descriptor={node.key_descriptor}
              existingKeyNodes={node.entries.map(([keyNode]) => keyNode)}
              draft={draft}
              onChange={(next) => {
                setDraft(next);
                clearFieldError(structureError, setStructureError);
              }}
              disabled={structureDisabled || atMaxLength}
              ariaLabel={`new ${node.name} key`}
              describedBy={structuralErrorProps["aria-describedby"]}
              invalid={Boolean(structureError)}
            />
            <div className="flex justify-end gap-2">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={onCancelAdd}
                disabled={operationPending}
                aria-label={`cancel add ${node.name} entry`}
              >
                Cancel
              </Button>
              <Button
                type="button"
                size="sm"
                onClick={onConfirmAdd}
                disabled={
                  draft === null || structureDisabled || atMaxLength
                }
                aria-label={`confirm add ${node.name} entry`}
                {...structuralErrorProps}
              >
                Add
              </Button>
            </div>
          </div>
        )}
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="w-full border-dashed text-zinc-500"
          disabled={
            structureDisabled ||
            atMaxLength ||
            keyDescriptorUnavailable ||
            draftOpen
          }
          onClick={onOpenAdd}
          aria-label={`add ${node.name} entry`}
          {...(descriptorError ? keyDescriptorErrorProps : structuralErrorProps)}
        >
          + Add Entry
        </Button>
      </div>
      <FieldError message={structureError} path={structureErrorPath} />
      <FieldError message={descriptorError} path={keyDescriptorErrorPath} />
      <FieldError message={node.error} />
    </FieldRow>
  );
}

function MappingEntry({
  keyNode,
  valueNode,
  descriptor,
  existingKeyNodes,
  mappingPath,
  entryIndex,
  valuePath,
  onRemove,
  removeDisabled,
  removeErrorProps,
  keyDisabled,
  keyDescriptorError,
  keyDescriptorErrorPath,
}: {
  keyNode: FormNodeData;
  valueNode: FormNodeData;
  descriptor: FormNodeData | null;
  existingKeyNodes: FormNodeData[];
  mappingPath: string;
  entryIndex: number;
  valuePath: string;
  onRemove: () => void;
  removeDisabled: boolean;
  removeErrorProps: ReturnType<typeof fieldErrorControlProps>;
  keyDisabled: boolean;
  keyDescriptorError: string | null;
  keyDescriptorErrorPath: string;
}) {
  const mutation = useApplyMutation();
  const flags = useFormFlags();
  const initialDraft =
    descriptor === null ? null : mappingKeyDraftFromNode(keyNode, descriptor);
  const [keyDraft, setKeyDraft] = useState<MappingKeyDraft>(initialDraft);
  const [keyError, setKeyError] = useState<string | null>(null);
  const [keyEditorRevision, setKeyEditorRevision] = useState(0);
  const keyErrorPath = `${valuePath}.key`;
  const keySubmitError = hasErrorAt(flags, keyErrorPath);
  const keyControlError = keyError ?? keyDescriptorError;
  const keyControlErrorPath = keyError ? keyErrorPath : keyDescriptorErrorPath;
  const keyErrored = Boolean(keyControlError) || keySubmitError;
  const keyErrorProps = fieldErrorControlProps(keyControlError, keyControlErrorPath);
  const keyDirty = !sameDraft(keyDraft, initialDraft);

  useEffect(() => {
    setKeyDraft(initialDraft);
    setKeyError(null);
    setKeyEditorRevision((current) => current + 1);
  }, [keyNode, descriptor]);

  const onConfirmRename = () => {
    if (keyDraft === null) return;
    mutation.mutate(
      {
        op: "rename_key",
        path: mappingPath,
        index: entryIndex,
        new_key: keyDraft.value,
        ...(keyDraft.choiceIndex === undefined
          ? {}
          : { new_key_choice_index: keyDraft.choiceIndex }),
      },
      {
        onSuccess: () => {
          setKeyDraft(initialDraft);
          setKeyError(null);
          setKeyEditorRevision((current) => current + 1);
        },
        onError: (error) =>
          setKeyError(error instanceof Error ? error.message : String(error)),
      },
    );
  };

  return (
    <div className="rounded-md border border-zinc-200 bg-zinc-50/50">
      <div className="flex items-center gap-2 px-3 py-1.5">
        <div
          id={fieldAnchorId(keyErrorPath)}
          data-field-path={keyErrorPath}
          className="min-w-0 flex-1"
        >
          {descriptor === null || mappingKeyDescriptorError(descriptor) !== null ? (
            <span className="text-xs font-mono">{entryKey(keyNode)}</span>
          ) : (
            <MappingKeyDraftEditor
              key={`${entryIndex}:${entryKey(keyNode)}:${keyEditorRevision}`}
              descriptor={descriptor}
              existingKeyNodes={existingKeyNodes}
              draft={keyDraft}
              onChange={(next) => {
                setKeyDraft(next);
                clearFieldError(keyError, setKeyError);
              }}
              disabled={keyDisabled}
              ariaLabel="entry key"
              describedBy={keyErrorProps["aria-describedby"]}
              invalid={keyErrored}
            />
          )}
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={keyDisabled || keyDraft === null || !keyDirty}
          onClick={onConfirmRename}
          aria-label={`confirm rename entry ${entryIndex + 1} key`}
          {...keyErrorProps}
        >
          Rename
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          disabled={removeDisabled}
          onClick={onRemove}
          aria-label={removeEntryLabel(keyNode, entryIndex)}
          {...removeErrorProps}
        >
          x
        </Button>
      </div>
      {keyError && (
        <div className="px-3 pb-2">
          <FieldError message={keyError} path={keyErrorPath} />
        </div>
      )}
      <div className="border-t border-zinc-200 bg-white p-3">
        <FormField node={valueNode} path={valuePath} />
      </div>
    </div>
  );
}
