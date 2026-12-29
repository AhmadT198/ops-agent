"use client";

import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { glide } from "./glide";

/** Lets the visitor's own scrolling win on every page, and ends a movement when they go to another one. */
export function Gliding() {
  const path = usePathname();
  useEffect(() => glide.listen(), [path]);
  return null;
}
