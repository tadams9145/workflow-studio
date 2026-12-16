export declare const callerRequest: unique symbol;
export declare const pricingRequests = "/api/pricing-review/v2/requests";
export declare const pricingReference: RegExp;
export declare function pricingKey(value: unknown): value is string;
/** Tilde is outside the key alphabet. URLs normalize even percent-encoded dot segments. */
export declare function pricingKeyPath(key: string): string;
/** The complete paths that may receive an application bearer, including query order. */
export declare function isApplicationPath(path: string, method: string): boolean;
