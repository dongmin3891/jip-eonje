// Test-only fetch transport. All XML generation is performed by a separate fixture Pod.
const nativeFetch = globalThis.fetch.bind(globalThis);
const endpoint = "https://apis.data.go.kr/1613000/RTMSDataSvcAptRent/getRTMSDataSvcAptRent";
globalThis.fetch = async (input, init) => {
  const url = new URL(typeof input === "string" || input instanceof URL ? input : input.url);
  if (url.origin + url.pathname !== endpoint || url.searchParams.get("serviceKey") !== "isolated-fixture-only") {
    console.log(JSON.stringify({ fixture: true, event: "blocked-external-fetch", origin: url.origin }));
    throw new Error("External fetch forbidden in isolated test");
  }
  const target = new URL("http://molit-fixture:8080/rent");
  target.search = url.search;
  return nativeFetch(target, { ...init, redirect: "error" });
};
