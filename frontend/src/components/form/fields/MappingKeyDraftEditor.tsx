import { useState } from "react";

import type { FormNodeData } from "@/api/schemas";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

export type MappingKeyDraft =
  | null
  | { value: unknown; choiceIndex?: number };

type Props = {
  descriptor: FormNodeData | null;
  existingKeyNodes: FormNodeData[];
  draft: MappingKeyDraft;
  onChange: (draft: MappingKeyDraft) => void;
  disabled: boolean;
  ariaLabel: string;
  describedBy?: string;
  invalid?: boolean;
};

function sameWireValue(left: unknown, right: unknown): boolean {
  if (Object.is(left, right)) return true;
  try {
    return JSON.stringify(left) === JSON.stringify(right);
  } catch {
    return false;
  }
}

function nodeWireValue(node: FormNodeData): unknown {
  if (node.kind === "sequence") {
    return node.items.map(nodeWireValue);
  }
  if ("value" in node) return node.value;
  return undefined;
}

function literalChoiceIndexes(node: FormNodeData, choices: unknown[]): number[] {
  const value = nodeWireValue(node);
  return choices.flatMap((choice, index) =>
    sameWireValue(choice, value) ? [index] : [],
  );
}

function usedLiteralChoiceIndexes(
  nodes: FormNodeData[],
  choices: unknown[],
): Set<number> {
  const used = new Set<number>();
  for (const node of nodes) {
    const value = nodeWireValue(node);
    choices.forEach((choice, index) => {
      if (sameWireValue(choice, value)) used.add(index);
    });
  }
  return used;
}

function enumChoiceIndex(
  node: FormNodeData,
  choices: Array<[string, unknown]>,
): number {
  const value = nodeWireValue(node);
  return choices.findIndex(
    ([name, member]) => sameWireValue(name, value) || sameWireValue(member, value),
  );
}

function choiceLabel(value: unknown): string {
  if (value === null) return "null";
  if (value === "") return '""';
  if (typeof value === "string") return value;
  const encoded = JSON.stringify(value);
  return encoded === undefined ? String(value) : encoded;
}

export function mappingKeyDescriptorError(
  descriptor: FormNodeData | null,
): string | null {
  if (descriptor === null) return "Mapping key descriptor is unavailable";
  if (descriptor.kind === "sequence") {
    return descriptor.origin === "tuple" || descriptor.origin === "tuple_fixed"
      ? null
      : `${descriptor.origin} mapping keys are not supported`;
  }
  if (
    descriptor.kind === "group" ||
    descriptor.kind === "mapping" ||
    descriptor.kind === "union" ||
    descriptor.kind === "secret" ||
    descriptor.kind === "pattern" ||
    descriptor.kind === "bytes"
  ) {
    return `${descriptor.kind} mapping keys are not supported`;
  }
  return null;
}

export function mappingKeyDraftFromNode(
  node: FormNodeData,
  descriptor: FormNodeData,
): MappingKeyDraft {
  if (descriptor.kind === "literal") {
    const matches = literalChoiceIndexes(node, descriptor.choices);
    if (matches.length === 1) {
      const choiceIndex = matches[0];
      return { value: descriptor.choices[choiceIndex], choiceIndex };
    }
    return { value: nodeWireValue(node) };
  }
  if (descriptor.kind === "enum") {
    const choiceIndex = enumChoiceIndex(node, descriptor.choices);
    return choiceIndex >= 0
      ? { value: descriptor.choices[choiceIndex][0], choiceIndex }
      : { value: nodeWireValue(node) };
  }
  return { value: nodeWireValue(node) };
}

export function initialMappingKeyDraft(
  descriptor: FormNodeData,
): MappingKeyDraft {
  if (
    descriptor.kind === "string" ||
    descriptor.kind === "any" ||
    descriptor.kind === "path"
  ) {
    return { value: "" };
  }
  if (
    descriptor.kind === "sequence" &&
    (descriptor.origin === "tuple" ||
      (descriptor.origin === "tuple_fixed" &&
        descriptor.slot_type_names?.length === 0))
  ) {
    return { value: [] };
  }
  return null;
}

function initialRawValue(draft: MappingKeyDraft, descriptor: FormNodeData): string {
  if (draft === null) return "";
  if (descriptor.kind === "sequence") {
    return JSON.stringify(draft.value);
  }
  if (draft.value === null || draft.value === undefined) return "";
  return String(draft.value);
}

export function MappingKeyDraftEditor({
  descriptor,
  existingKeyNodes,
  draft,
  onChange,
  disabled,
  ariaLabel,
  describedBy,
  invalid,
}: Props) {
  const [raw, setRaw] = useState(() =>
    descriptor === null ? "" : initialRawValue(draft, descriptor),
  );

  if (descriptor === null || mappingKeyDescriptorError(descriptor) !== null) {
    return null;
  }

  if (descriptor.kind === "literal") {
    const used = usedLiteralChoiceIndexes(existingKeyNodes, descriptor.choices);
    return (
      <Select
        value={draft?.choiceIndex === undefined ? "" : String(draft.choiceIndex)}
        onValueChange={(picked) => {
          const choiceIndex = Number(picked);
          onChange({ value: descriptor.choices[choiceIndex], choiceIndex });
        }}
        disabled={disabled}
      >
        <SelectTrigger
          aria-label={ariaLabel}
          aria-describedby={describedBy}
          aria-invalid={invalid || undefined}
        >
          <SelectValue placeholder="Select a key" />
        </SelectTrigger>
        <SelectContent>
          {descriptor.choices.map((choice, index) => (
            <SelectItem
              key={`${index}:${choiceLabel(choice)}`}
              value={String(index)}
              disabled={used.has(index)}
            >
              {choiceLabel(choice)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    );
  }

  if (descriptor.kind === "enum") {
    const used = new Set(
      existingKeyNodes
        .map((node) => enumChoiceIndex(node, descriptor.choices))
        .filter((index) => index >= 0),
    );
    return (
      <Select
        value={draft?.choiceIndex === undefined ? "" : String(draft.choiceIndex)}
        onValueChange={(picked) => {
          const choiceIndex = Number(picked);
          onChange({ value: descriptor.choices[choiceIndex][0], choiceIndex });
        }}
        disabled={disabled}
      >
        <SelectTrigger
          aria-label={ariaLabel}
          aria-describedby={describedBy}
          aria-invalid={invalid || undefined}
        >
          <SelectValue placeholder="Select a key" />
        </SelectTrigger>
        <SelectContent>
          {descriptor.choices.map(([name], index) => (
            <SelectItem
              key={`${index}:${name}`}
              value={String(index)}
              disabled={used.has(index)}
            >
              {name}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    );
  }

  if (descriptor.kind === "bool") {
    const choices = [false, true] as const;
    const used = new Set(
      existingKeyNodes.map(nodeWireValue).flatMap((value) => {
        const index = choices.findIndex((choice) => Object.is(choice, value));
        return index >= 0 ? [index] : [];
      }),
    );
    const selected =
      draft === null
        ? ""
        : draft.choiceIndex !== undefined
          ? String(draft.choiceIndex)
          : String(choices.findIndex((choice) => Object.is(choice, draft.value)));
    return (
      <Select
        value={selected}
        onValueChange={(picked) => {
          const choiceIndex = Number(picked);
          onChange({ value: choices[choiceIndex], choiceIndex });
        }}
        disabled={disabled}
      >
        <SelectTrigger
          aria-label={ariaLabel}
          aria-describedby={describedBy}
          aria-invalid={invalid || undefined}
        >
          <SelectValue placeholder="Select a key" />
        </SelectTrigger>
        <SelectContent>
          {choices.map((choice, index) => (
            <SelectItem
              key={String(choice)}
              value={String(index)}
              disabled={used.has(index)}
            >
              {String(choice)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    );
  }

  const isTuple =
    descriptor.kind === "sequence" &&
    (descriptor.origin === "tuple" || descriptor.origin === "tuple_fixed");
  const acceptsEmptyString =
    descriptor.kind === "string" ||
    descriptor.kind === "any" ||
    descriptor.kind === "path";
  const inputType =
    descriptor.kind === "date"
      ? "date"
      : descriptor.kind === "datetime"
        ? "datetime-local"
        : descriptor.kind === "time"
          ? "time"
          : descriptor.kind === "email"
            ? "email"
            : descriptor.kind === "url"
              ? "url"
              : descriptor.kind === "int"
                ? "number"
                : "text";
  const inputMode =
    descriptor.kind === "float" || descriptor.kind === "decimal"
      ? "decimal"
      : undefined;

  return (
    <Input
      type={inputType}
      inputMode={inputMode}
      step={inputType === "number" ? "any" : undefined}
      value={raw}
      onChange={(event) => {
        const next = event.target.value;
        setRaw(next);
        if (isTuple) {
          try {
            const parsed: unknown = JSON.parse(next);
            const expectedLength =
              descriptor.kind === "sequence" &&
              descriptor.origin === "tuple_fixed"
                ? descriptor.slot_type_names?.length
                : undefined;
            onChange(
              Array.isArray(parsed) &&
                (expectedLength === undefined || parsed.length === expectedLength)
                ? { value: parsed }
                : null,
            );
          } catch {
            onChange(null);
          }
          return;
        }
        onChange(next === "" && !acceptsEmptyString ? null : { value: next });
      }}
      placeholder={isTuple ? "JSON array, for example [1, 2]" : undefined}
      aria-label={ariaLabel}
      aria-describedby={describedBy}
      aria-invalid={invalid || undefined}
      disabled={disabled}
    />
  );
}
