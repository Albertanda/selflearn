import { expect, type Locator, type Page } from "@playwright/test";

async function chooseAction(
  trigger: Locator,
  menuTestId: string,
  actionTestId: string,
): Promise<Locator> {
  const page = trigger.page();
  await trigger.click();
  const menu = page.getByTestId(menuTestId);
  await expect(menu).toBeVisible();
  const action = menu.getByTestId(actionTestId);
  await expect(action).toBeVisible();
  await action.click();
  return action;
}

export async function chooseMaterialAction(row: Locator, actionTestId: string): Promise<Locator> {
  return chooseAction(row.getByTestId("material-more"), "material-more-menu", actionTestId);
}

export async function chooseProjectAction(item: Locator, actionTestId: string): Promise<Locator> {
  return chooseAction(item.getByTestId("project-more"), "project-more-menu", actionTestId);
}

export async function chooseMemberAction(member: Locator, actionTestId: string): Promise<Locator> {
  return chooseAction(member.getByTestId("member-more"), "member-more-menu", actionTestId);
}

export async function openDocumentRecognition(row: Locator): Promise<void> {
  await chooseMaterialAction(row, "open-document-recognition");
  await expect(row.page().getByTestId("document-recognition-panel")).toBeVisible();
}

export async function openMaterialPreview(row: Locator): Promise<void> {
  await row.getByTestId("preview-material").click();
  await expect(row.page().getByTestId("material-preview")).toBeVisible();
}

export async function closeMaterialPreview(page: Page): Promise<void> {
  await page.getByTestId("material-preview-close").click();
}
