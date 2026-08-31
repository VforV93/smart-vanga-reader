import { FilePlus2, X } from "lucide-react";
import { useState } from "react";

import { OpenChapter } from "@/components/open-chapter";
import { OpenProgress } from "@/components/open-progress";
import { useOpenChapter, type OpenMachine } from "@/hooks/use-open-chapter";

/**
 * From "here is my file" to "the chapter is open".
 *
 * The picker and the progress are separate halves because the library
 * screens use only the second one: there a chapter is started by
 * clicking a row, and the same phase cards then narrate it. This is the
 * whole flow for a page that has nothing else to start one with.
 *
 * Two presentations. On a browser with no library this is the point of
 * the page, so the picker is a card that is always open. On the library
 * screen it is the thing you do for the one file that isn't on your
 * shelf, so it starts as a line of text and unfolds into the same picker
 * when asked. The machine underneath is identical.
 */
export function OpenFlow({ variant }: { variant: "card" | "compact" }) {
  const machine = useOpenChapter();
  return (
    <div className="space-y-4">
      <OpenProgress machine={machine} onReconnect={null} />
      <OpenPicker variant={variant} machine={machine} />
    </div>
  );
}

/**
 * The way in for a file that isn't in any library. Renders nothing
 * while an open is running — one chapter at a time, and the phase cards
 * are already saying which.
 */
export function OpenPicker({
  variant,
  machine,
}: {
  variant: "card" | "compact";
  machine: OpenMachine;
}) {
  const [unfolded, setUnfolded] = useState(false);
  if (machine.busy) return null;

  return (
    <div className="space-y-4">
      {variant === "compact" && (
        <Prompt unfolded={unfolded} onToggle={() => setUnfolded(!unfolded)} />
      )}
      {(variant === "card" || unfolded) && (
        <OpenChapter onOpen={(source) => void machine.open(source)} />
      )}
    </div>
  );
}

/**
 * The demoted entry point. A line rather than a card, because on the
 * library screen the shelf is the answer to "what do I read" and this
 * is only for the file that isn't on it yet.
 */
function Prompt({
  unfolded,
  onToggle,
}: {
  unfolded: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      className="inline-flex items-center gap-2 rounded-md px-2 py-1 text-xs text-muted-foreground transition-colors hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-primary"
    >
      {unfolded ? (
        <X className="h-3.5 w-3.5" aria-hidden />
      ) : (
        <FilePlus2 className="h-3.5 w-3.5" aria-hidden />
      )}
      {unfolded ? "Never mind" : "Open a single file instead"}
    </button>
  );
}
