import { WhatsNew } from '@/components/shared/whats-new';

import { HeaderNotifications } from './header-notifications';
import { HeaderSearch } from './header-search';

/**
 * Search, What's new and notifications. Drawn once per page: by the site header, or by the chat's own bar on the pages
 * that have no site header. A second copy would bind ⌘K twice and toast every notification twice.
 */
export function HeaderActions({ compact }: { compact?: boolean }) {
  return (
    <>
      <HeaderSearch iconOnly={compact} />
      <WhatsNew />
      <HeaderNotifications />
    </>
  );
}
