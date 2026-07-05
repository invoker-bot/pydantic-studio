import { useEffect, useState } from "react";
import type { z } from "zod";

import { useApplyMutation } from "@/api/mutations";
import type { StringNodeSchema } from "@/api/schemas";
import { Description } from "@/components/form/chrome/Description";
import { FieldError, clearFieldError, fieldErrorControlProps } from "@/components/form/chrome/FieldError";
import { FieldHeader } from "@/components/form/chrome/FieldHeader";
import { FieldRow } from "@/components/form/chrome/FieldRow";
import { RequiredBadge } from "@/components/form/chrome/RequiredBadge";
import { StringConstraintChips } from "@/components/form/chrome/StringConstraintChips";
import { TypeBadge } from "@/components/form/chrome/TypeBadge";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

type StringNode = z.infer<typeof StringNodeSchema>;

export function StringField({ node, path }: { node: StringNode; path: string }) {
  const mutation = useApplyMutation();
  const [local, setLocal] = useState<string>(node.value ?? "");
  const [error, setError] = useState<string | null>(node.error);

  // Re-sync local state when the server pushes a new tree (after a
  // successful mutation OR an external refetch). Without this, edits
  // by other tabs / mutations elsewhere wouldn't surface here.
  useEffect(() => {
    setLocal(node.value ?? "");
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
        <StringConstraintChips constraints={node} />
      </FieldHeader>
      {node.description && <Description>{node.description}</Description>}
      <Input
        id={`field-${path}`}
        {...fieldErrorControlProps(error, path)}
        name={node.name}
        value={local}
        type={node.secret ? "password" : "text"}
        onChange={(e) => {
          setLocal(e.target.value);
          clearFieldError(error, setError);
        }}
        onBlur={() => {
          if (local === (node.value ?? "")) return;   // no-op
          mutation.mutate(
            { op: "set_value", path, value: local },
            {
              onError: (e) => {
                setLocal(node.value ?? "");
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
