'use client';

import type * as React from 'react';

import { useSidebar } from '@/components/ui/sidebar';
import { closesPhoneMenu } from '@/lib/phone-menu';

/**
 * Around a sidebar's contents: choosing any link closes the phone sheet, so the page it loads is not left covered.
 * React bubbles a menu's clicks here too, so links in the sidebar's dropdowns close it as well.
 */
export function ClosesOnLink({ children }: { children: React.ReactNode }) {
  const { isMobile, setOpenMobile } = useSidebar();
  return (
    <div className="contents" onClick={(e) => closesPhoneMenu(isMobile, e.target as Element) && setOpenMobile(false)}>
      {children}
    </div>
  );
}
