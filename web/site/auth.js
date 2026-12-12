/* Sign-in for Master of Starbour: email and password straight to Amazon Cognito, or Google through Cognito's
   sign-in domain (authorisation code with PKCE). Passwords go from the browser to Cognito only, never to the game's API.
   The session (ID token and refresh token) is kept in this browser's localStorage. */
"use strict";

(function () {
  const C = window.STARBOUR_CONFIG || {};
  const KEY = "starbour.session.v1";
  const PKCE = "starbour.pkce.v1";

  function b64url(bytes) {
    let s = "";
    bytes.forEach((b) => { s += String.fromCharCode(b); });
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function claims(jwt) {
    try {
      const part = jwt.split(".")[1].replace(/-/g, "+").replace(/_/g, "/");
      const json = decodeURIComponent(atob(part).split("").map((c) => "%" + c.charCodeAt(0).toString(16).padStart(2, "0")).join(""));
      return JSON.parse(json);
    } catch (e) {
      return {};
    }
  }

  function load() {
    try { return JSON.parse(localStorage.getItem(KEY) || "null"); } catch (e) { return null; }
  }

  function store(s) {
    if (s) localStorage.setItem(KEY, JSON.stringify(s)); else localStorage.removeItem(KEY);
  }

  function fromTokens(idToken, refreshToken, via) {
    const c = claims(idToken);
    return { id: idToken, refresh: refreshToken, exp: c.exp || 0, email: c.email || "", via };
  }

  class AuthError extends Error {
    constructor(code, message) { super(message); this.code = code; }
  }

  const FRIENDLY = {
    NotAuthorizedException: "That email and password do not match an account.",
    UserNotFoundException: "That email and password do not match an account.",
    UsernameExistsException: "An account with this email already exists. Sign in instead.",
    CodeMismatchException: "That code is not right. Check the latest email and try again.",
    ExpiredCodeException: "That code has expired. Send a new one.",
    LimitExceededException: "Too many attempts. Wait a few minutes, then try again.",
    TooManyRequestsException: "Too many attempts. Wait a few minutes, then try again.",
    TooManyFailedAttemptsException: "Too many attempts. Wait a few minutes, then try again.",
    CodeDeliveryFailureException: "The email with your code could not be sent. Check the address and try again.",
  };

  async function idp(target, body) {
    let r;
    try {
      r = await fetch(`https://cognito-idp.${C.region}.amazonaws.com/`, {
        method: "POST",
        headers: { "Content-Type": "application/x-amz-json-1.1", "X-Amz-Target": `AWSCognitoIdentityProviderService.${target}` },
        body: JSON.stringify(body),
      });
    } catch (e) {
      throw new AuthError("Network", "Could not reach the sign-in service. Check your connection.");
    }
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      const code = String(j.__type || "Error").split("#").pop();
      throw new AuthError(code, FRIENDLY[code] || j.message || "Sign-in failed. Try again.");
    }
    return j;
  }

  async function tokenEndpoint(params) {
    const r = await fetch(`https://${C.authDomain}/oauth2/token`, {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams(params).toString(),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new AuthError(j.error || "Error", "Google sign-in did not finish. Try again.");
    return j;
  }

  const Auth = {
    AuthError,
    session() {
      return load();
    },

    async idToken() {
      const s = load();
      if (!s) return null;
      if (C.devAuth) return s.id;
      const now = Date.now() / 1000;
      if (s.exp - now > 120) return s.id;
      try {
        let fresh;
        if (s.via === "google") {
          const j = await tokenEndpoint({ grant_type: "refresh_token", client_id: C.clientId, refresh_token: s.refresh });
          fresh = fromTokens(j.id_token, s.refresh, "google");
        } else {
          const j = await idp("InitiateAuth", { AuthFlow: "REFRESH_TOKEN_AUTH", ClientId: C.clientId, AuthParameters: { REFRESH_TOKEN: s.refresh } });
          fresh = fromTokens(j.AuthenticationResult.IdToken, s.refresh, "password");
        }
        store(fresh);
        return fresh.id;
      } catch (e) {
        store(null);
        return null;
      }
    },

    async signIn(email, password) {
      if (C.devAuth) {
        store({ id: "dev:" + email, refresh: "", exp: 9e9, email, via: "dev" });
        return;
      }
      const j = await idp("InitiateAuth", { AuthFlow: "USER_PASSWORD_AUTH", ClientId: C.clientId, AuthParameters: { USERNAME: email, PASSWORD: password } });
      if (!j.AuthenticationResult) throw new AuthError("Challenge", "This account needs a step the site does not support. Reset your password.");
      store(fromTokens(j.AuthenticationResult.IdToken, j.AuthenticationResult.RefreshToken, "password"));
    },

    signUp(email, password) {
      return idp("SignUp", { ClientId: C.clientId, Username: email, Password: password, UserAttributes: [{ Name: "email", Value: email }] });
    },
    confirm(email, code) {
      return idp("ConfirmSignUp", { ClientId: C.clientId, Username: email, ConfirmationCode: code });
    },
    resend(email) {
      return idp("ResendConfirmationCode", { ClientId: C.clientId, Username: email });
    },
    forgot(email) {
      return idp("ForgotPassword", { ClientId: C.clientId, Username: email });
    },
    resetPassword(email, code, password) {
      return idp("ConfirmForgotPassword", { ClientId: C.clientId, Username: email, ConfirmationCode: code, Password: password });
    },

    async googleStart() {
      const verifier = b64url(crypto.getRandomValues(new Uint8Array(48)));
      const state = b64url(crypto.getRandomValues(new Uint8Array(16)));
      const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
      sessionStorage.setItem(PKCE, JSON.stringify({ verifier, state }));
      const q = new URLSearchParams({
        response_type: "code", client_id: C.clientId, redirect_uri: C.redirectUri, identity_provider: "Google",
        scope: "openid email profile", state, code_challenge: b64url(digest), code_challenge_method: "S256",
      });
      location.assign(`https://${C.authDomain}/oauth2/authorize?${q}`);
    },

    /* After Google sends the person back: swap the one-time code for tokens. Returns true if it signed someone in. */
    async handleRedirect() {
      const q = new URLSearchParams(location.search);
      if (!q.has("code") && !q.has("error")) return false;
      const clean = () => history.replaceState(null, "", location.pathname);
      if (q.has("error")) {
        clean();
        throw new AuthError(q.get("error"), q.get("error_description") || "Google sign-in was cancelled.");
      }
      const saved = JSON.parse(sessionStorage.getItem(PKCE) || "{}");
      sessionStorage.removeItem(PKCE);
      clean();
      if (!saved.verifier || saved.state !== q.get("state")) throw new AuthError("State", "Google sign-in did not finish. Try again.");
      const j = await tokenEndpoint({ grant_type: "authorization_code", client_id: C.clientId, code: q.get("code"),
                                      redirect_uri: C.redirectUri, code_verifier: saved.verifier });
      store(fromTokens(j.id_token, j.refresh_token, "google"));
      return true;
    },

    signOut() {
      const s = load();
      store(null);
      if (s && s.via === "google" && !C.devAuth) {
        const q = new URLSearchParams({ client_id: C.clientId, logout_uri: C.redirectUri });
        location.assign(`https://${C.authDomain}/logout?${q}`);
      } else {
        location.reload();
      }
    },
  };

  window.StarbourAuth = Auth;
})();
