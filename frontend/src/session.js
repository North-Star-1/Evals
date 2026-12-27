import {createApiClient} from "./core.js";

// Local launcher only. Keep the short-lived identity in memory, including on renewal.
export async function localClient() {
  const config = await fetch("/workspace/config", {cache:"no-store"});
  if (!config.ok || !(await config.json()).local) return null;
  let credential;
  let expires = 0;
  let renewal;
  async function renew() {
    const response = await fetch("/workspace/local-session", {
      method:"POST", headers:{"X-Evals-Local":"1"}, cache:"no-store", redirect:"error"
    });
    if (!response.ok) throw new Error("Open the workspace from the local launcher to sign in.");
    credential = (await response.json()).token;
    if (!credential) throw new Error("Local sign-in failed.");
    expires = Date.now() + 50 * 60 * 1000;
  }
  await renew();
  return createApiClient({token:"", fetch:async (url,options) => {
    if (Date.now() >= expires) {
      renewal ??= renew().finally(() => { renewal = null; });
      await renewal;
    }
    return fetch(url,{...options,redirect:"error",headers:{
      ...options.headers, Authorization:"Bearer " + credential, "X-Evals-Local":"1"
    }});
  }});
}
