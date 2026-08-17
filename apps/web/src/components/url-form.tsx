import { ArrowRight } from "lucide-react";
import { FormEvent, useState } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

/**
 * Paste-a-URL entry, superseded by {@link MangaSearch}.
 *
 * Currently unrendered and kept deliberately: it is the front end of the
 * MangaKatana path, which the API still accepts (both hosts remain in
 * `SVR_ALLOWED_HOSTS`). Dropping it back into `home.tsx` in place of
 * `MangaSearch` restores the old flow without touching the backend.
 */
interface UrlFormProps {
  disabled: boolean;
  error: string | null;
  onSubmit: (url: string) => void;
}

export function UrlForm({ disabled, error, onSubmit }: UrlFormProps) {
  const [value, setValue] = useState("");

  function handle(e: FormEvent) {
    e.preventDefault();
    const trimmed = value.trim();
    if (!trimmed) return;
    onSubmit(trimmed);
  }

  return (
    <form onSubmit={handle} className="space-y-2">
      <div className="flex gap-2">
        <Input
          type="url"
          inputMode="url"
          placeholder="https://mangakatana.com/manga/…/c1"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          disabled={disabled}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? "url-error" : undefined}
          autoFocus
        />
        <Button type="submit" disabled={disabled || !value.trim()}>
          Read
          <ArrowRight className="h-4 w-4" />
        </Button>
      </div>
      {error && (
        <p id="url-error" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </form>
  );
}
