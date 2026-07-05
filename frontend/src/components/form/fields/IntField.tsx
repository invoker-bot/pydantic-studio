import { useEffect, useState } from "react";
import type { z } from "zod";

import { useApplyMutation } from "@/api/mutations";
import type { IntNodeSchema } from "@/api/schemas";
import { Description } from "@/components/form/chrome/Description";
import { FieldError, clearFieldError, fieldErrorControlProps } from "@/components/form/chrome/FieldError";
import { FieldHeader } from "@/components/form/chrome/FieldHeader";
import { FieldRow } from "@/components/form/chrome/FieldRow";
import { NumericConstraintChips } from "@/components/form/chrome/NumericConstraintChips";
import { RequiredBadge } from "@/components/form/chrome/RequiredBadge";
import { TypeBadge } from "@/components/form/chrome/TypeBadge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type IntNode = z.infer<typeof IntNodeSchema>;
type ParsedIntWireValue =
  | { ok: true; value: number | string | null }
  | { ok: false; error: string };

const DECIMAL_INT_RE = /^[+-]?\d+$/;

function formatIntWireValue(value: IntNode["value"]): string {
  return value !== null && value !== undefined ? String(value) : "";
}

function parseIntWireValue(raw: string): ParsedIntWireValue {
  const trimmed = raw.trim();
  if (trimmed === "") {
    return { ok: true, value: null };
  }
  if (DECIMAL_INT_RE.test(trimmed)) {
    const parsed = Number(trimmed);
    return {
      ok: true,
      value: Number.isSafeInteger(parsed) ? parsed : trimmed,
    };
  }
  const parsed = Number(trimmed);
  if (Number.isNaN(parsed)) {
    return { ok: false, error: `'${raw}' is not a number` };
  }
  return { ok: true, value: parsed };
}

export function IntField({ node, path }: { node: IntNode; path: string }) {
  const mutation = useApplyMutation();
  const initial = formatIntWireValue(node.value);
  const [local, setLocal] = useState<string>(initial);
  const [error, setError] = useState<string | null>(node.error);

  useEffect(() => {
    setLocal(formatIntWireValue(node.value));
    setError(node.error);
  }, [node.value, node.error]);

  return (
    <FieldRow>
      <FieldHeader>
        <Label htmlFor={`field-${path}`} className="text-sm font-medium">
          {node.name}
        </Label>
        <TypeBadge node={node} />
        {node.required && <RequiredBadge />}
        <NumericConstraintChips constraints={node} />
      </FieldHeader>
      {node.description && <Description>{node.description}</Description>}
      <Input
        id={`field-${path}`}
        {...fieldErrorControlProps(error, path)}
        name={node.name}
        type="number"
        value={local}
        onChange={(e) => {
          setLocal(e.target.value);
          clearFieldError(error, setError);
        }}
        onBlur={() => {
          if (local === initial) return;
          // Local parse for the obvious "not a number" case.
          // The server still does authoritative validation
          // (range / multiple_of / etc.) and may reject.
          const parsed = parseIntWireValue(local);
          if (!parsed.ok) {
            setError(parsed.error);
            return;
          }
          mutation.mutate(
            { op: "set_value", path, value: parsed.value },
            {
              onError: (e) => {
                setLocal(formatIntWireValue(node.value));
                setError(e instanceof Error ? e.message : String(e));
              },
            },
          );
        }}
      />
      <FieldError message={error} path={path} />
    </FieldRow>
  );
}
