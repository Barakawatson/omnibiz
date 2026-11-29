import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Login } from "./pages/Login";
import { Admin } from "./pages/admin/Admin";
import { BackOffice } from "./pages/backoffice/BackOffice";
import { Pos } from "./pages/pos/Pos";
import { bindDb } from "./lib/db";
import { navigate, useAuth, useClaims } from "./lib/store";

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } } });

export function App() {
  const [path, setPath] = useState(location.pathname);
  const claims = useClaims();
  const signedIn = useAuth((s) => !!s.access);

  useEffect(() => {
    const on = () => setPath(location.pathname);
    window.addEventListener("popstate", on);
    return () => window.removeEventListener("popstate", on);
  }, []);

  let page = <Login />;
  if (signedIn && claims) {
    const platform = claims.tid === null;
    if (path.startsWith("/admin") && platform) page = <Admin />;
    else if (path.startsWith("/app") && !platform) page = <BackOffice />;
    else if (path.startsWith("/pos") && !platform) { bindDb(claims.tid, claims.bid); page = <Pos />; }
    else {
      // Land each kind of user where they belong.
      queueMicrotask(() => navigate(platform ? "/admin" : "/pos"));
      page = <p className="p-6 text-slate-500">Loading...</p>;
    }
  }
  return <QueryClientProvider client={queryClient}>{page}</QueryClientProvider>;
}
