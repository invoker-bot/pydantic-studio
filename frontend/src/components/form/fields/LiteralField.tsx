import { useEffect, useState } from "react";
import type { z } from "zod";

import { useApplyMutation } from "@/api/mutations";
import type { LiteralNodeSchema } from "@/api/schemas";
import { Description } from "@/components/form/chrome/Description";
import { FieldError, clearFieldError, fieldErrorControlProps } from "@/components/form/chrome/FieldError";
import { FieldHeader } from "@/components/form/chrome/FieldHeader";
import { FieldRow } from "@/components/form/chrome/FieldRow";
import { RequiredBadge } from "@/components/form/chrome/RequiredBadge";
import { TypeBadge } from "@/components/form/chrome/TypeBadge";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

type LiteralNode = z.infer<typeof LiteralNodeSchema>;

const JSON_INTEGER_RE = /^-?(0|[1-9]\d*)$/;

function isUnsafeIntegerString(value: string): boolean {
  if (!JSON_INTEGER_RE.test(value)) return false;
  return !Number.isSafeInteger(Number(value));
}

function choiceIndexValue(node: LiteralNode): string {
  const index = node.choices.findIndex((choice) => Object.is(choice, node.value));
  return index >= 0 ? String(index) : "";
}

export function LiteralField({ node, path }: { node: LiteralNode; path: string }) {
  const mutation = useApplyMutation();
  const [local, setLocal] = useState<string>(choiceIndexValue(node));
  const [error, setError] = useState<string | null>(node.error);

  useEffect(() => {
    setLocal(choiceIndexValue(node));
    setError(node.error);
  }, [node.value, node.error, node.choices]);

  return (
    <FieldRow>
      <FieldHeader>
        <Label htmlFor={`field-${path}`} className="text-sm font-medium">
          {node.name}
        </Label>
        <TypeBadge node={node} />
        {node.required && <RequiredBadge />}
      </FieldHeader>
      {node.description && <Description>{node.description}</Description>}
      <Select
        value={local}
        onValueChange={(picked) => {
          setLocal(picked);
          clearFieldError(error, setError);
          const choiceIndex = Number(picked);
          const hasChoiceIndex =
            Number.isInteger(choiceIndex) &&
            choiceIndex >= 0 &&
            choiceIndex < node.choices.length;
          const valueToSend = hasChoiceIndex ? node.choices[choiceIndex] : picked;
          const valueEncoding = isUnsafeIntegerString(String(valueToSend))
            ? "int-string"
            : undefined;
          mutation.mutate(
            {
              op: "set_value",
              path,
              value: valueToSend,
              ...(valueEncoding ? { value_encoding: valueEncoding } : {}),
              ...(hasChoiceIndex ? { choice_index: choiceIndex } : {}),
            },
            {
              onError: (e) => {
                setLocal(choiceIndexValue(node));
                setError(e instanceof Error ? e.message : String(e));
              },
            },
          );
        }}
      >
        <SelectTrigger
          id={`field-${path}`}
          {...fieldErrorControlProps(error, path)}
          name={node.name}
        >
          <SelectValue placeholder="Select..." />
        </SelectTrigger>
        <SelectContent>
          {node.choices.map((choice, index) => {
            const str = String(choice);
            return <SelectItem key={`${index}:${str}`} value={String(index)}>{str}</SelectItem>;
          })}
        </SelectContent>
      </Select>
      <FieldError message={error} path={path} />
    </FieldRow>
  );
}
