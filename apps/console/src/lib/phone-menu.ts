/** Whether a click inside a sidebar closes it: on a phone it is a sheet over the page a chosen link loads. */
export const closesPhoneMenu = (phone: boolean, target: { closest: (selector: string) => unknown }): boolean => phone && !!target.closest('a[href]');
