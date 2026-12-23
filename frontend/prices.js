// The price list, in US dollars before tax: the only place it is written. Used by the pricing page and the admin screens.
const PRICES = {
  trial: { name: "Trial", base: 0, included: 10, extra: 0, max: 10, resumes: 50, screenings: 3 },
  single: { name: "Single opening", base: 59, included: 40, extra: 1.5, max: 100 },
  small: { name: "Campus drive, 200", base: 399, included: 200, extra: 1.5 },
  standard: { name: "Campus drive, 500", base: 799, included: 500, extra: 1.5 },
};

// free: candidates given on top of the allowance at no charge.
const priceFor = (offer, assessed, free = 0) => offer.base + Math.max(0, assessed - offer.included - free) * offer.extra;

const dollars = amount => {                                   // $249, or $0.90 when there are cents
  const cents = Math.round(amount * 100), digits = cents % 100 ? 2 : 0;
  return "$" + (cents / 100).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
};
