import { LibraryView } from "@/components/library/library-view";

/**
 * `/library`. The same view the home page shows once a folder is
 * connected — this route exists so there is somewhere to send a reader
 * who has no library yet, and somewhere for the series pages to go back
 * to.
 */
export function LibraryPage() {
  return <LibraryView />;
}
