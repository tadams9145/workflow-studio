/**
 * Every certified type that reserves a workflow ID: its pin, and its definition as the
 * canonical JSON the pin's digest is taken over. Nothing here can be changed.
 */
export declare const shippedTypes: readonly {
    readonly id: string;
    readonly version: number;
    readonly digest: string;
    readonly definition: string;
}[];
