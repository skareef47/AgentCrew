// Public Supabase configuration for the login page.
// The anon/publishable key is safe to expose in frontend code — it only
// identifies the project; row-level security + the backend JWT checks do
// the real authorization. NEVER put the service_role key here.
//
// Leave both empty to use the built-in email-code sign-in (Phase 10).
// Fill them in to switch the login page to Supabase magic links.
window.SUPABASE_CONFIG = {
  url: "",
  anonKey: "",
};
