import { useEffect, useState } from "react";
import { resolveTargets, type TargetPlace } from "../api";
import { place } from "../place";

const known = new Map<string, TargetPlace>();
const asked = new Set<string>();

/** Which machine or country each landing host belongs to, as far as Hop knows. */
export function useLandingPlaces(hosts: string[]): ReadonlyMap<string, TargetPlace> {
  const [places, setPlaces] = useState<ReadonlyMap<string, TargetPlace>>(known);
  const wanted = [...new Set(hosts.map((host) => host.toLowerCase()).filter(Boolean))].sort().join("\n");

  useEffect(() => {
    // The server answers for at most 64 hosts at a time.
    const batch = wanted.split("\n").filter((host) => host && !asked.has(host)).slice(0, 64);
    if (place.telegram || batch.length === 0) return;
    batch.forEach((host) => asked.add(host));
    resolveTargets(batch).then(
      (found) => {
        Object.entries(found).forEach(([host, place]) => known.set(host, place));
        setPlaces(new Map(known));
      },
      (err: unknown) => console.warn("landing hosts could not be looked up", err),
    );
  }, [wanted, places]);

  return places;
}
