import { initializeApp, getApp, getApps } from "https://www.gstatic.com/firebasejs/11.10.0/firebase-app.js";
import { getAuth } from "https://www.gstatic.com/firebasejs/11.10.0/firebase-auth.js";

const config = JSON.parse(document.getElementById("firebase-config").textContent);
const app = getApps().length ? getApp() : initializeApp(config);
export const auth = getAuth(app);
