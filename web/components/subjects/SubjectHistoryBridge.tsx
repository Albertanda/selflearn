/** Install before hydration so Next's popstate handler cannot unmount a dirty
 * subject before its local guard runs. Inactive on every other page; no router
 * or History method is replaced and no draft data is stored globally. */
export default function SubjectHistoryBridge() {
  return <script id="subject-history-bridge" dangerouslySetInnerHTML={{__html: `(() => {
    const key = '__selflearnSubjectHistory';
    if (window[key]) return;
    const bridge = window[key] = { onPopState: null };
    window.addEventListener('popstate', event => bridge.onPopState?.(event), true);
  })();`}} />;
}
