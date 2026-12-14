import { redirect } from 'next/navigation';

/** The Policy library moved to its own address; old links and bookmarks land there. */
export default function PolicyLibraryRedirect() {
  redirect('/risk/library');
}
